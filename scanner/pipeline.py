"""End-to-end pipeline: ingest -> classify -> score -> match -> report.

One place where the layers are wired together, so the CLI, the notebooks and the
replay script all take the same path rather than each re-assembling it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Sequence

from .classify import classify_all, coverage_summary
from .config import Config
from .ingest import IngestRun, run_ingestion
from .report import build_manifest, build_markdown, write_feed
from .score import FundamentalsStore, ScoringWeights, score_all, score_summary
from .sources.base import AnnouncementSource
from .watchlist import SplitFeed, Watchlist, split_feed

log = logging.getLogger(__name__)


@dataclass(slots=True)
class PipelineResult:
    report_date: date
    run: IngestRun
    scored: list[Any] = field(default_factory=list)
    feed: SplitFeed = field(default_factory=SplitFeed)
    markdown: str = ""
    manifest: dict[str, Any] = field(default_factory=dict)
    classification_summary: dict[str, Any] = field(default_factory=dict)
    score_summary: dict[str, Any] = field(default_factory=dict)
    unresolved_watchlist: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """False when any source failed -- the report is not a full picture."""
        return self.run.complete


def load_fundamentals(config: Config, root: Path | None = None) -> FundamentalsStore | None:
    """Load the Screener export named in config, if any.

    Returns an empty store rather than None when the file is configured but
    absent, so downstream code reports magnitudes as unknown instead of skipping
    the sizing step entirely.
    """
    csv_path = config.fundamentals_csv
    if csv_path is None:
        return None
    if root is not None and not csv_path.is_absolute():
        csv_path = root / csv_path
    store = FundamentalsStore.from_csv(csv_path)
    if len(store) == 0:
        log.warning(
            "No fundamentals loaded from %s — every magnitude will be reported as unknown, "
            "not assumed to be average",
            csv_path,
        )
    return store


def run_pipeline(
    config: Config,
    from_date: date,
    to_date: date,
    *,
    sources: Sequence[AnnouncementSource] | None = None,
    store: FundamentalsStore | None = None,
    run: IngestRun | None = None,
) -> PipelineResult:
    """Run every built layer over a date range.

    ``run`` lets a caller supply an already-completed ingestion (the replay script
    does this); ``sources`` lets one be constructed with specific adapters.
    """
    if run is None:
        run = run_ingestion(config, from_date, to_date, sources=sources)

    weights = ScoringWeights.from_config(config.scoring)
    watchlist = Watchlist.from_entries(config.watchlist)

    classified = classify_all(run.announcements)
    scored = score_all(classified, store, weights)
    feed = split_feed(scored, watchlist, store)

    cls_summary = coverage_summary(classified)
    sc_summary = score_summary(scored)
    unresolved = watchlist.unresolved_entries(store)
    if unresolved:
        log.warning(
            "Watchlist entries absent from the fundamentals file (typo, rename or delisting?): %s",
            ", ".join(unresolved),
        )

    manifest = build_manifest(
        to_date,
        feed,
        run=run,
        classification_summary=cls_summary,
        score_summary=sc_summary,
        unresolved_watchlist=unresolved,
    )
    markdown = build_markdown(
        to_date,
        feed,
        watchlist,
        run=run,
        classification_summary=cls_summary,
        score_summary=sc_summary,
        unresolved_watchlist=unresolved,
    )

    return PipelineResult(
        report_date=to_date,
        run=run,
        scored=scored,
        feed=feed,
        markdown=markdown,
        manifest=manifest,
        classification_summary=cls_summary,
        score_summary=sc_summary,
        unresolved_watchlist=unresolved,
    )


def write_report(result: PipelineResult, output_dir: str | Path) -> dict[str, Path]:
    return write_feed(output_dir, result.report_date, result.feed, result.markdown, result.manifest)
