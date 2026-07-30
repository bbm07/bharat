from __future__ import annotations

import csv
import json
from datetime import date, datetime

import pytest

from scanner.classify import classify_all
from scanner.config import Config
from scanner.ingest import IngestRun
from scanner.models import IST, Announcement
from scanner.report import FEED_COLUMNS, build_manifest, build_markdown, flat_rows, write_feed
from scanner.score import Fundamentals, FundamentalsStore, score_all
from scanner.sources.base import SourceResult, SourceStatus
from scanner.watchlist import Watchlist, split_feed

DAY = date(2026, 7, 29)


def ann(headline="Received an order worth Rs. 4,250 Crore.",
        subcategory="Award of Order / Receipt of Order", **kw) -> Announcement:
    base = dict(
        source="NSE",
        source_id="s-1",
        source_reliability=1.0,
        company_name="Test Ltd",
        disclosed_at=datetime(2026, 7, 29, 15, 0, tzinfo=IST),
        source_url="https://example.com/filing.pdf",
    )
    base.update(kw)
    return Announcement(headline=headline, subcategory=subcategory, **base)


@pytest.fixture
def store():
    return FundamentalsStore([
        Fundamentals(symbol="RELIANCE", bse_scrip_code="500325", annual_revenue=1005000.0,
                     market_cap=1925000.0),
        Fundamentals(symbol="SMALLCAP", annual_revenue=760.0, market_cap=820.0),
    ])


@pytest.fixture
def feed(store):
    items = classify_all([
        ann(nse_symbol="RELIANCE", source_id="a"),
        ann(nse_symbol="SMALLCAP", source_id="b"),
        ann(nse_symbol="TCS", source_id="c",
            headline="Resignation of the Chief Financial Officer.",
            subcategory="Change in Management"),
        ann(nse_symbol="TCS", source_id="d",
            headline="Intimation of board meeting.", subcategory="Board Meeting Intimation"),
    ])
    scored = score_all(items, store)
    return split_feed(scored, Watchlist.from_entries(["RELIANCE"]), store)


def ok_run(announcements=()):
    run = IngestRun(from_date=DAY, to_date=DAY, started_at=datetime(2026, 7, 30, tzinfo=IST))
    run.results = [SourceResult(source="BSE", status=SourceStatus.OK),
                   SourceResult(source="NSE", status=SourceStatus.OK)]
    run.announcements = list(announcements)
    return run


def failed_run():
    run = IngestRun(from_date=DAY, to_date=DAY, started_at=datetime(2026, 7, 30, tzinfo=IST))
    run.results = [SourceResult(source="BSE", status=SourceStatus.OK),
                   SourceResult(source="NSE", status=SourceStatus.FAILED, error="HTTP 503 after 3 attempts")]
    return run


# ===========================================================================
# Markdown
# ===========================================================================


def test_report_has_both_sections(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]))
    assert "# Value events — 29 Jul 2026" in md
    assert "## Watchlist (1 company followed)" in md  # singular
    assert "## Market-wide" in md


def test_watchlist_rows_are_separated_from_market_wide(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]))
    watchlist_part, market_part = md.split("## Market-wide")
    assert "RELIANCE" in watchlist_part
    assert "RELIANCE" not in market_part
    assert "SMALLCAP" in market_part


def test_every_row_carries_a_reason_not_a_bare_number(feed):
    """The brief forbids emitting a bare score."""
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]))
    for line in md.splitlines():
        if line.startswith("| ▲") or line.startswith("| ▼"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            rationale = cells[5]
            assert len(rationale) > 20, line
            assert not rationale.replace("-", "").replace(".", "").isdigit()


def test_rows_include_direction_marks_and_source_links(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]))
    assert "▲" in md and "▼" in md
    assert "[filing](https://example.com/filing.pdf)" in md


def test_incomplete_coverage_warning_comes_before_the_feed(feed):
    """A short feed on a broken day must not read like a quiet market."""
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]), run=failed_run())
    assert "INCOMPLETE COVERAGE" in md
    assert md.index("INCOMPLETE COVERAGE") < md.index("## Watchlist")
    assert "must not be read as 'no events'" in md
    assert "HTTP 503" in md
    assert "**NSE**" in md


def test_complete_run_has_no_warning(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]), run=ok_run([ann()]))
    assert "INCOMPLETE" not in md


def test_genuinely_quiet_day_says_so_explicitly(store):
    """Zero rows with every source healthy is a different statement."""
    empty = split_feed([], Watchlist.from_entries(["RELIANCE"]), store)
    md = build_markdown(DAY, empty, Watchlist.from_entries(["RELIANCE"]), run=ok_run([]))
    assert "genuine non-trading or very quiet day" in md
    assert "INCOMPLETE" not in md


def test_no_watchlist_configured_explains_itself(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries([]))
    assert "No watchlist configured" in md
    assert "config/config.yaml" in md


def test_coverage_section_reports_unknowns_and_unsized(feed):
    md = build_markdown(
        DAY, feed, Watchlist.from_entries(["RELIANCE"]),
        classification_summary={"unknown": 3, "unknown_rate": 0.25},
        score_summary={"needed_magnitude": 4, "magnitude_unknown": 2,
                       "magnitude_unknown_rate": 0.5, "direction_unresolved": 1,
                       "mean_confidence": 0.72},
    )
    assert "**3** disclosures the rule table did not recognise" in md
    assert "**2/4** events needing a denominator could not be sized" in md
    assert "never assumed to be average" in md
    assert "**1** directionally unresolved" in md
    assert "mean confidence **0.72**" in md


def test_suppressed_count_is_stated(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]))
    assert "suppressed as procedural noise or unjudged" in md


def test_unsized_rows_are_flagged_in_the_table():
    items = classify_all([ann(nse_symbol="GHOST", source_id="g")])
    feed = split_feed(score_all(items, None), Watchlist.from_entries([]))
    md = build_markdown(DAY, feed, Watchlist.from_entries([]))
    assert "_(unsized)_" in md


def test_needs_review_section_appears_when_relevant():
    items = classify_all([ann(nse_symbol="X", headline="Please find enclosed.", subcategory="")])
    feed = split_feed(score_all(items, None), Watchlist.from_entries([]))
    md = build_markdown(DAY, feed, Watchlist.from_entries([]))
    assert "## Needs review" in md
    assert "unjudged, not noise" in md


def test_report_states_that_scores_are_uncalibrated(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]))
    assert "uncalibrated" in md
    assert "triage queue, not a signal" in md


def test_unresolved_watchlist_entries_are_warned_about(feed):
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]),
                        unresolved_watchlist=["RELAINCE"])
    assert "RELAINCE" in md
    assert "typo, rename or delisting" in md


def test_pipe_characters_in_a_company_name_do_not_break_the_table():
    """The ticker cell falls back to the company name, which comes from the
    exchange and can contain anything -- including a pipe."""
    items = classify_all([ann(company_name="Alpha | Beta Industries Ltd",
                              nse_symbol=None, bse_scrip_code=None)])
    feed = split_feed(score_all(items, None), Watchlist.from_entries([]))
    md = build_markdown(DAY, feed, Watchlist.from_entries([]))
    row = next(line for line in md.splitlines() if line.startswith("| ▲"))
    assert "\\|" in row
    # 7 cells => 8 delimiting pipes; the escaped one must not add a column
    assert row.replace("\\|", "").count("|") == 8


def test_headline_is_not_rendered_in_the_table_but_is_in_the_feed(tmp_path, store):
    """The brief's row spec is ticker/event/tier/score/direction/rationale/link.

    Detail belongs in the machine-readable feed, so a consumer that needs the
    original wording has it without the markdown table becoming unreadable.
    """
    headline = "Received a Letter of Award for an order worth Rs. 4,250 Crore from NHAI."
    items = classify_all([ann(nse_symbol="SMALLCAP", headline=headline)])
    feed = split_feed(score_all(items, store), Watchlist.from_entries([]))
    md = build_markdown(DAY, feed, Watchlist.from_entries([]))
    assert headline not in md

    paths = write_feed(tmp_path, DAY, feed, md, build_manifest(DAY, feed, run=ok_run([ann()])))
    assert headline in paths["csv"].read_text(encoding="utf-8")
    assert headline in paths["json"].read_text(encoding="utf-8")


# ===========================================================================
# JSON / CSV feed
# ===========================================================================


def test_flat_rows_are_numbered_per_section(feed):
    rows = flat_rows(feed)
    watchlist_rows = [r for r in rows if r["section"] == "watchlist"]
    market_rows = [r for r in rows if r["section"] == "market_wide"]
    assert [r["rank"] for r in watchlist_rows] == list(range(1, len(watchlist_rows) + 1))
    assert [r["rank"] for r in market_rows] == list(range(1, len(market_rows) + 1))


def test_flat_rows_cover_every_declared_column(feed):
    for row in flat_rows(feed):
        assert set(FEED_COLUMNS) <= set(row)


def test_manifest_records_coverage_and_calibration(feed):
    manifest = build_manifest(DAY, feed, run=failed_run())
    assert manifest["coverage_complete"] is False
    assert manifest["failed_sources"] == ["NSE"]
    # stated in the data, not only the prose
    assert manifest["scores_calibrated"] is False
    assert manifest["report_date"] == "2026-07-29"


def test_manifest_coverage_is_true_on_a_healthy_run(feed):
    assert build_manifest(DAY, feed, run=ok_run([ann()]))["coverage_complete"] is True


def test_write_feed_produces_all_three_files(tmp_path, feed):
    manifest = build_manifest(DAY, feed, run=ok_run([ann()]))
    md = build_markdown(DAY, feed, Watchlist.from_entries(["RELIANCE"]))
    paths = write_feed(tmp_path, DAY, feed, md, manifest)

    assert paths["markdown"].name == "report_20260729.md"
    assert paths["markdown"].read_text(encoding="utf-8").startswith("# Value events")

    payload = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert payload["manifest"]["coverage_complete"] is True
    assert len(payload["watchlist"]) == len(feed.watchlist)
    assert len(payload["market_wide"]) == len(feed.market_wide)
    # each JSON row carries all three layers
    row = payload["watchlist"][0]
    assert "headline" in row and "classification" in row and "score" in row
    assert "raw" not in row

    with paths["csv"].open(encoding="utf-8", newline="") as fh:
        csv_rows = list(csv.DictReader(fh))
    assert len(csv_rows) == feed.total_ranked
    assert list(csv_rows[0]) == FEED_COLUMNS


def test_incomplete_report_is_tagged_in_the_filename(tmp_path, feed):
    manifest = build_manifest(DAY, feed, run=failed_run())
    paths = write_feed(tmp_path, DAY, feed, "# partial", manifest)
    assert "INCOMPLETE" in paths["markdown"].name
    assert "INCOMPLETE" in paths["json"].name
    assert "INCOMPLETE" in paths["csv"].name


def test_utf8_survives_the_report_files(tmp_path, store):
    """The cp1252 hazard, at the output layer."""
    items = classify_all([ann(nse_symbol="SMALLCAP",
                              headline="Order worth ₹4,250 crore — L&T’s largest")])
    feed = split_feed(score_all(items, store), Watchlist.from_entries([]))
    manifest = build_manifest(DAY, feed, run=ok_run([ann()]))
    md = build_markdown(DAY, feed, Watchlist.from_entries([]))
    paths = write_feed(tmp_path, DAY, feed, md, manifest)

    # The markdown carries ₹ and an em-dash via the rationale and the title.
    markdown_text = paths["markdown"].read_text(encoding="utf-8")
    assert "₹4,250 cr" in markdown_text
    assert "—" in markdown_text
    # The feeds carry the original headline verbatim, curly quote and all.
    assert "₹4,250 crore — L&T’s largest" in paths["csv"].read_text(encoding="utf-8")
    assert "₹4,250 crore — L&T’s largest" in paths["json"].read_text(encoding="utf-8")
