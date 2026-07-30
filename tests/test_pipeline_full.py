"""End-to-end through every built layer: ingest -> classify -> score -> match -> report.

Driven from the recorded payloads, so the seams between all five layers are
exercised together.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest

from conftest import FakeResponse, FakeSession
from scanner.config import Config
from scanner.ingest import run_ingestion
from scanner.pipeline import run_pipeline, write_report
from scanner.score import FundamentalsStore
from scanner.sources.bse import BSEAnnouncementSource
from scanner.sources.nse import NSEAnnouncementSource

DAY = date(2026, 7, 29)
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _bse(bse_pages):
    def handler(url, params):
        page = int((params or {}).get("pageno", 1))
        if page <= len(bse_pages):
            return FakeResponse(bse_pages[page - 1])
        return FakeResponse({"Table": [], "Table1": [{"ROWCNT": 6}]})

    return BSEAnnouncementSource(session=FakeSession(handler), page_size_hint=4)


def _nse(nse_rows, fail=False):
    def handler(url, params):
        if "api/" in url:
            if fail:
                return FakeResponse(None, status_code=503, text="unavailable")
            return FakeResponse(nse_rows)
        return FakeResponse(None, status_code=200, text="<html/>")

    return NSEAnnouncementSource(session=FakeSession(handler))


@pytest.fixture
def store():
    return FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")


def build(bse_pages, nse_rows, store, watchlist=("RELIANCE", "LT"), fail_nse=False):
    config = Config.load()
    config.watchlist = list(watchlist)
    run = run_ingestion(config, DAY, DAY, sources=[_bse(bse_pages), _nse(nse_rows, fail=fail_nse)])
    return run_pipeline(config, DAY, DAY, store=store, run=run)


# -- the happy path ---------------------------------------------------------


def test_pipeline_produces_a_split_ranked_feed(bse_pages, nse_rows, store):
    result = build(bse_pages, nse_rows, store)
    assert result.complete is True
    assert result.feed.total_ranked == 5
    assert result.feed.watchlist
    assert result.feed.market_wide
    assert result.markdown.startswith("# Value events")


def test_bse_rows_reach_the_watchlist_via_the_fundamentals_cross_reference(bse_pages, nse_rows, store):
    """A symbol watchlist must catch BSE rows, which carry no NSE symbol."""
    result = build(bse_pages, nse_rows, store, watchlist=("RELIANCE",))
    sources = {i.announcement.source for i in result.feed.watchlist}
    assert sources == {"BSE", "NSE"}, "the BSE copy of the Reliance filing was dropped"


def test_calibration_case_is_absent_from_the_report(bse_pages, nse_rows, store):
    result = build(bse_pages, nse_rows, store)
    ranked = result.feed.watchlist + result.feed.market_wide
    assert all(not i.classification.is_wholly_owned_internal_reorg for i in ranked)
    assert "internal_reorg_wos" not in result.markdown


def test_reliance_order_ranks_below_the_rating_upgrade(bse_pages, nse_rows, store):
    """0.4% of revenue is not news, however large the headline number."""
    result = build(bse_pages, nse_rows, store, watchlist=("RELIANCE",))
    scores = {
        (i.announcement.nse_symbol or i.announcement.bse_scrip_code): i.score.value
        for i in result.feed.watchlist + result.feed.market_wide
    }
    assert scores["RELIANCE"] < scores["SBIN"]


def test_report_files_are_written(tmp_path, bse_pages, nse_rows, store):
    result = build(bse_pages, nse_rows, store)
    paths = write_report(result, tmp_path)

    assert paths["markdown"].name == "report_20260729.md"
    assert "## Watchlist" in paths["markdown"].read_text(encoding="utf-8")

    payload = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert payload["manifest"]["coverage_complete"] is True
    assert payload["manifest"]["scores_calibrated"] is False

    with paths["csv"].open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == result.feed.total_ranked


# -- the degraded paths -----------------------------------------------------


def test_failed_source_makes_the_report_incomplete(tmp_path, bse_pages, nse_rows, store):
    result = build(bse_pages, nse_rows, store, fail_nse=True)
    assert result.complete is False
    assert "INCOMPLETE COVERAGE" in result.markdown
    # the warning precedes the content
    assert result.markdown.index("INCOMPLETE COVERAGE") < result.markdown.index("## Watchlist")

    paths = write_report(result, tmp_path)
    assert "INCOMPLETE" in paths["markdown"].name
    assert json.loads(paths["json"].read_text(encoding="utf-8"))["manifest"]["coverage_complete"] is False


def test_pipeline_without_fundamentals_still_reports(bse_pages, nse_rows):
    """No Screener export: a feed is still produced, flagged as unsized."""
    result = build(bse_pages, nse_rows, store=None)
    assert result.feed.total_ranked > 0
    assert result.score_summary["magnitude_unknown"] > 0
    assert "_(unsized)_" in result.markdown
    assert "never assumed to be average" in result.markdown


def test_unresolved_watchlist_entry_is_reported(bse_pages, nse_rows, store):
    result = build(bse_pages, nse_rows, store, watchlist=("RELIANCE", "RELAINCE"))
    assert "RELAINCE" in result.unresolved_watchlist
    assert "RELAINCE" in result.markdown


def test_empty_watchlist_puts_everything_market_wide(bse_pages, nse_rows, store):
    result = build(bse_pages, nse_rows, store, watchlist=())
    assert result.feed.watchlist == []
    assert result.feed.market_wide
    assert "No watchlist configured" in result.markdown


def test_report_never_claims_calibration(bse_pages, nse_rows, store):
    result = build(bse_pages, nse_rows, store)
    assert "uncalibrated" in result.markdown
    assert result.manifest["scores_calibrated"] is False
