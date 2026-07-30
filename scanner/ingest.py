"""Layer 1 orchestration: run the enabled sources, merge, persist.

The invariant this module exists to protect: **an incomplete pull is never
presented as a complete one.** :class:`IngestRun` records a status per source,
and :attr:`IngestRun.complete` is false whenever any enabled source failed. A
zero-row run that is ``complete`` means the market was quiet; a zero-row run
that is not ``complete`` means we do not know. Downstream layers must branch on
that flag rather than on ``len(announcements)``.

Persistence is snapshot-per-run, not overwrite-in-place: a failed run cannot
clobber a good earlier snapshot of the same day.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from .config import Config
from .models import FLAT_COLUMNS, Announcement
from .sources.base import AnnouncementSource, SourceResult, SourceStatus
from .sources.bse import BSEAnnouncementSource
from .sources.nse import NSEAnnouncementSource
from .utils.io import write_csv, write_json

log = logging.getLogger(__name__)

# name -> adapter class, for config-driven construction
SOURCE_REGISTRY: dict[str, type[AnnouncementSource]] = {
    "bse": BSEAnnouncementSource,
    "nse": NSEAnnouncementSource,
}


@dataclass(slots=True)
class IngestRun:
    """Result of one ingestion run over a date range."""

    from_date: date
    to_date: date
    started_at: datetime
    finished_at: datetime | None = None
    announcements: list[Announcement] = field(default_factory=list)
    results: list[SourceResult] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """True only if every source we attempted returned successfully."""
        attempted = [r for r in self.results if r.status is not SourceStatus.DISABLED]
        return bool(attempted) and all(r.status is SourceStatus.OK for r in attempted)

    @property
    def failed_sources(self) -> list[str]:
        return [r.source for r in self.results if r.status is SourceStatus.FAILED]

    @property
    def counts_by_source(self) -> dict[str, int]:
        return {r.source: r.count for r in self.results}

    def manifest(self) -> dict[str, Any]:
        """Run metadata written alongside the data, so a snapshot self-describes."""
        return {
            "from_date": self.from_date.isoformat(),
            "to_date": self.to_date.isoformat(),
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "complete": self.complete,
            "total_announcements": len(self.announcements),
            "counts_by_source": self.counts_by_source,
            "sources": [
                {
                    "source": r.source,
                    "status": r.status.value,
                    "count": r.count,
                    "pages_fetched": r.pages_fetched,
                    "unparsed_rows": len(r.unparsed),
                    "error": r.error,
                }
                for r in self.results
            ],
        }

    def summary_lines(self) -> list[str]:
        lines = [
            f"Ingest {self.from_date} .. {self.to_date}: "
            f"{len(self.announcements)} announcements from {len(self.results)} source(s)"
        ]
        lines.extend("  " + r.summary() for r in self.results)
        if not self.complete:
            lines.append(
                "  WARNING: run is INCOMPLETE ("
                + ", ".join(self.failed_sources or ["no sources attempted"])
                + ") -- do not read the gap as 'no events'."
            )
        return lines


def build_sources(config: Config) -> list[AnnouncementSource]:
    """Instantiate the enabled sources named in config."""
    sources: list[AnnouncementSource] = []
    for name, cls in SOURCE_REGISTRY.items():
        sc = config.source(name)
        if not sc.enabled:
            log.info("Source %s disabled in config; skipping", name.upper())
            continue
        kwargs: dict[str, Any] = {"timeout": sc.timeout_seconds}
        # Pass through only the options this adapter's __init__ accepts, so a
        # stray config key is a logged warning rather than a TypeError.
        accepted = cls.__init__.__code__.co_varnames
        for key, value in sc.options.items():
            if key in accepted:
                kwargs[key] = value
            else:
                log.warning("Ignoring unknown option sources.%s.%s", name, key)
        sources.append(cls(**kwargs))
    return sources


def dedupe(announcements: Iterable[Announcement]) -> list[Announcement]:
    """Drop repeats of the same source row, preserving order.

    Cross-source duplicates (the same filing on both BSE and NSE) are *kept* --
    they carry different category codes and Layer 2 wants both. They share a
    ``content_fingerprint`` for whoever wants to collapse them later.
    """
    seen: set[str] = set()
    out: list[Announcement] = []
    for ann in announcements:
        if ann.dedupe_key in seen:
            continue
        seen.add(ann.dedupe_key)
        out.append(ann)
    return out


def run_ingestion(
    config: Config,
    from_date: date,
    to_date: date,
    sources: Sequence[AnnouncementSource] | None = None,
) -> IngestRun:
    """Fetch from every enabled source and merge into one normalised list."""
    if from_date > to_date:
        raise ValueError(f"from_date {from_date} is after to_date {to_date}")

    run = IngestRun(from_date=from_date, to_date=to_date, started_at=datetime.now(timezone.utc))
    active = list(sources) if sources is not None else build_sources(config)

    if not active:
        log.error("No sources enabled -- nothing to ingest")

    for source in active:
        log.info("Fetching %s for %s .. %s", source.name, from_date, to_date)
        result = source.fetch(from_date, to_date)
        run.results.append(result)
        run.announcements.extend(result.announcements)
        log.info("%s", result.summary())

    run.announcements = dedupe(run.announcements)
    # Newest first, with undated rows last. The first key element must be
    # "has a timestamp" (not "is missing one") because reverse=True would
    # otherwise float the undated rows to the top of the report.
    run.announcements.sort(
        key=lambda a: (a.disclosed_at is not None, a.disclosed_at or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
    run.finished_at = datetime.now(timezone.utc)
    return run


def persist(run: IngestRun, output_dir: str | Path) -> dict[str, Path]:
    """Write a self-describing snapshot: JSON (with raw), CSV (flat), manifest.

    Filenames carry the run timestamp so a later failed run cannot overwrite an
    earlier good snapshot of the same date range.
    """
    out = Path(output_dir)
    stamp = run.started_at.strftime("%Y%m%dT%H%M%SZ")
    tag = f"{run.from_date:%Y%m%d}_{run.to_date:%Y%m%d}_{stamp}"
    if not run.complete:
        # Make incompleteness visible in the filename, not just the manifest.
        tag += "_INCOMPLETE"

    paths = {
        "json": write_json(
            out / f"announcements_{tag}.json",
            {"manifest": run.manifest(), "announcements": [a.to_dict() for a in run.announcements]},
        ),
        "csv": write_csv(
            out / f"announcements_{tag}.csv",
            (a.to_dict(include_raw=False) for a in run.announcements),
            FLAT_COLUMNS,
        ),
        "manifest": write_json(out / f"manifest_{tag}.json", run.manifest()),
    }
    for kind, path in paths.items():
        log.info("Wrote %s: %s", kind, path)
    return paths


def to_dataframe(announcements: Sequence[Announcement]):
    """Flat DataFrame view, for the notebook. pandas is imported lazily."""
    import pandas as pd

    rows = [a.to_dict(include_raw=False) for a in announcements]
    return pd.DataFrame(rows, columns=FLAT_COLUMNS)
