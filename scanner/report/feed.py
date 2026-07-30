"""Layer 5: machine-readable output (JSON + CSV).

The JSON carries the full three-layer record per row -- Layer 1's normalised
announcement, Layer 2's verdict, Layer 3's score with its arithmetic -- plus a
manifest so a consumer can tell a quiet day from a broken one without a second
file. The CSV is the flat view for a spreadsheet.

Both go through :mod:`scanner.utils.io`, so utf-8 and ``newline=""`` are applied.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from ..models import IST
from ..utils.io import write_csv, write_json, write_text
from ..watchlist import SplitFeed

#: Flat column order for the CSV feed.
FEED_COLUMNS: list[str] = [
    "rank",
    "section",
    "score",
    "abs_score",
    "direction",
    "confidence",
    "tier",
    "event_type",
    "nse_symbol",
    "bse_scrip_code",
    "company_name",
    "disclosed_at",
    "source",
    "category",
    "subcategory",
    "headline",
    "rationale",
    "magnitude_basis",
    "magnitude_known",
    "extracted_value_crore",
    "needs_review",
    "source_url",
]


def _flat_row(item: Any, rank_position: int, section: str) -> dict[str, Any]:
    ann, cls, score = item.announcement, item.classification, item.score
    return {
        "rank": rank_position,
        "section": section,
        "score": round(score.value, 2),
        "abs_score": round(score.abs_value, 2),
        "direction": score.to_dict()["direction_label"],
        "confidence": score.confidence,
        "tier": cls.tier.value,
        "event_type": cls.event_type.value,
        "nse_symbol": ann.nse_symbol or "",
        "bse_scrip_code": ann.bse_scrip_code or "",
        "company_name": ann.company_name,
        "disclosed_at": ann.disclosed_at.isoformat() if ann.disclosed_at else "",
        "source": ann.source,
        "category": ann.category,
        "subcategory": ann.subcategory,
        "headline": ann.headline,
        "rationale": score.rationale,
        "magnitude_basis": score.magnitude_basis or "",
        "magnitude_known": score.magnitude_known,
        "extracted_value_crore": score.extracted_value_crore,
        "needs_review": cls.needs_review,
        "source_url": ann.source_url or "",
    }


def flat_rows(feed: SplitFeed) -> list[dict[str, Any]]:
    """The ranked feed as flat dicts, watchlist first then market-wide."""
    rows: list[dict[str, Any]] = []
    for position, item in enumerate(feed.watchlist, start=1):
        rows.append(_flat_row(item, position, "watchlist"))
    for position, item in enumerate(feed.market_wide, start=1):
        rows.append(_flat_row(item, position, "market_wide"))
    return rows


def build_manifest(
    report_date: date,
    feed: SplitFeed,
    *,
    run: Any | None = None,
    classification_summary: dict[str, Any] | None = None,
    score_summary: dict[str, Any] | None = None,
    unresolved_watchlist: Sequence[str] = (),
) -> dict[str, Any]:
    """Report metadata. ``coverage_complete`` is the field consumers must read."""
    return {
        "report_date": report_date.isoformat(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # False means announcements are missing -- do not read a short feed as a
        # quiet market.
        "coverage_complete": bool(run.complete) if run is not None else None,
        "failed_sources": list(run.failed_sources) if run is not None else [],
        "counts": feed.counts(),
        "classification": classification_summary or {},
        "scoring": score_summary or {},
        "unresolved_watchlist_entries": list(unresolved_watchlist),
        "scores_calibrated": False,  # stated in the data, not just the prose
    }


def write_feed(
    output_dir: str | Path,
    report_date: date,
    feed: SplitFeed,
    markdown: str,
    manifest: dict[str, Any],
) -> dict[str, Path]:
    """Write report.md, feed.json and feed.csv for the day.

    An incomplete run is tagged in the filename, matching Layer 1's snapshot
    convention, so a partial report cannot be mistaken for a full one on disk.
    """
    out = Path(output_dir)
    tag = f"{report_date:%Y%m%d}"
    if manifest.get("coverage_complete") is False:
        tag += "_INCOMPLETE"

    rows = flat_rows(feed)
    return {
        "markdown": write_text(out / f"report_{tag}.md", markdown),
        "json": write_json(
            out / f"feed_{tag}.json",
            {
                "manifest": manifest,
                "watchlist": [i.to_dict(include_raw=False) for i in feed.watchlist],
                "market_wide": [i.to_dict(include_raw=False) for i in feed.market_wide],
            },
        ),
        "csv": write_csv(out / f"feed_{tag}.csv", rows, FEED_COLUMNS),
    }
