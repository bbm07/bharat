"""Layer 5: the daily markdown report.

Design rules, in priority order:

1. **State coverage before content.** If a source failed, that warning is the
   first thing in the report -- a short feed on a broken day must never read like
   a quiet market. This is Layer 1's invariant surfaced where a human sees it.
2. **Never print a bare number.** Every row carries the one-line reason, and
   unsized rows are marked, so a score is never mistaken for a measurement it
   is not.
3. **Say what was dropped.** The suppressed-noise count and the unknown rate are
   part of the report, not hidden diagnostics.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Sequence

from ..models import IST
from ..watchlist import SplitFeed, Watchlist

_DIRECTION_MARK = {1: "▲", -1: "▼", 0: "•"}


def _escape(text: str) -> str:
    """Make text safe inside a markdown table cell."""
    return str(text or "").replace("|", "\\|").replace("\n", " ").strip()


def _ticker(announcement: Any) -> str:
    return (
        announcement.nse_symbol
        or (f"BSE:{announcement.bse_scrip_code}" if announcement.bse_scrip_code else "")
        or announcement.company_name[:22]
        or "?"
    )


def _row(item: Any) -> str:
    ann, cls, score = item.announcement, item.classification, item.score
    mark = _DIRECTION_MARK.get(score.direction, "•")
    link = f"[filing]({ann.source_url})" if ann.source_url else "—"
    flags = []
    if not score.magnitude_known:
        flags.append("unsized")
    if cls.needs_review:
        flags.append("review")
    flag_text = f" _({', '.join(flags)})_" if flags else ""
    return (
        f"| {mark} **{score.value:+.0f}** | {_escape(_ticker(ann))} | {cls.event_type.value} | "
        f"{cls.tier.value} | {score.confidence:.2f} | {_escape(score.rationale)}{flag_text} | {link} |"
    )


_TABLE_HEADER = (
    "| Score | Ticker | Event | Tier | Conf | Why it matters | Source |\n"
    "|------:|--------|-------|:----:|-----:|----------------|--------|"
)


def _section(title: str, items: Sequence[Any], empty_note: str) -> list[str]:
    lines = [f"## {title}", ""]
    if not items:
        lines += [f"_{empty_note}_", ""]
        return lines
    lines += [_TABLE_HEADER]
    lines += [_row(item) for item in items]
    lines.append("")
    return lines


def build_markdown(
    report_date: date,
    feed: SplitFeed,
    watchlist: Watchlist,
    *,
    run: Any | None = None,
    classification_summary: dict[str, Any] | None = None,
    score_summary: dict[str, Any] | None = None,
    unresolved_watchlist: Sequence[str] = (),
    generated_at: datetime | None = None,
) -> str:
    """Render the daily ranked feed as markdown."""
    generated = generated_at or datetime.now(IST)
    lines: list[str] = [
        f"# Value events — {report_date:%d %b %Y}",
        "",
        f"_Generated {generated:%Y-%m-%d %H:%M} IST_",
        "",
    ]

    # -- 1. coverage first -------------------------------------------------
    if run is not None and not run.complete:
        failed = ", ".join(run.failed_sources) or "unknown"
        lines += [
            "> **⚠ INCOMPLETE COVERAGE — this report is not a full picture of the day.**",
            f"> Failed source(s): **{failed}**. Announcements from those sources are missing, and the",
            "> gap must not be read as 'no events'. Re-run once the source recovers.",
            "",
        ]
        for result in getattr(run, "results", []):
            if result.error:
                lines.append(f"> - `{result.source}`: {_escape(result.error)[:220]}")
        lines.append("")
    elif run is not None and not run.announcements:
        lines += [
            "> No announcements were filed in this range, and every source reported successfully —",
            "> a genuine non-trading or very quiet day, not a coverage gap.",
            "",
        ]

    # -- 2. the feed -------------------------------------------------------
    if watchlist.is_empty:
        lines += [
            "## Watchlist",
            "",
            "_No watchlist configured — set `watchlist:` in `config/config.yaml` to split this "
            "report by the companies you follow. Everything appears under Market-wide._",
            "",
        ]
    else:
        followed = len(watchlist)
        lines += _section(
            f"Watchlist ({followed} {'company' if followed == 1 else 'companies'} followed)",
            feed.watchlist,
            "No value events for watchlisted companies today.",
        )

    lines += _section("Market-wide", feed.market_wide, "No value events found.")

    # -- 3. what needs a human --------------------------------------------
    if feed.needs_review:
        lines += [
            "## Needs review",
            "",
            "Low-confidence or contested calls. These are surfaced deliberately rather than "
            "silently resolved — an unrecognised or ambiguous filing is unjudged, not noise.",
            "",
            _TABLE_HEADER,
        ]
        lines += [_row(item) for item in feed.needs_review]
        lines.append("")

    # -- 4. what was dropped, and how confident we are in the numbers ------
    lines += ["## Coverage", ""]
    counts = feed.counts()
    lines.append(
        f"- **{feed.total_ranked}** ranked value events "
        f"({counts['watchlist']} watchlist, {counts['market_wide']} market-wide)"
    )
    lines.append(f"- **{counts['suppressed']}** suppressed as procedural noise or unjudged")

    if classification_summary:
        unknown = classification_summary.get("unknown", 0)
        rate = classification_summary.get("unknown_rate", 0.0)
        lines.append(
            f"- **{unknown}** disclosures the rule table did not recognise "
            f"({rate:.0%} unknown rate) — flagged for review, not filed as noise"
        )
    if score_summary:
        needed = score_summary.get("needed_magnitude", 0)
        unsized = score_summary.get("magnitude_unknown", 0)
        if needed:
            lines.append(
                f"- **{unsized}/{needed}** events needing a denominator could not be sized "
                f"({score_summary.get('magnitude_unknown_rate', 0.0):.0%}) — marked _unsized_ above, "
                f"never assumed to be average"
            )
        if score_summary.get("direction_unresolved"):
            lines.append(
                f"- **{score_summary['direction_unresolved']}** directionally unresolved "
                f"(scored 0 rather than guessing a sign)"
            )
        lines.append(f"- mean confidence **{score_summary.get('mean_confidence', 0.0):.2f}**")

    if unresolved_watchlist:
        lines += [
            "",
            f"- ⚠ **{len(unresolved_watchlist)}** watchlist entr"
            f"{'y is' if len(unresolved_watchlist) == 1 else 'ies are'} absent from the fundamentals "
            f"file — possible typo, rename or delisting: "
            + ", ".join(f"`{s}`" for s in unresolved_watchlist[:12]),
        ]

    lines += [
        "",
        "---",
        "",
        "_Scores are signed [-100, +100] and **uncalibrated** — base weights and magnitude curves "
        "are engineering judgement, not fitted to realised returns. Layer 6 (event-study backtest) "
        "is what determines whether this ordering has real edge. Treat the ranking as a triage "
        "queue, not a signal._",
        "",
    ]
    return "\n".join(lines)
