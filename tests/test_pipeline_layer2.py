"""End-to-end: recorded exchange payload -> normalised -> classified.

The unit tests in ``test_classify.py`` feed the classifier hand-built
``Announcement`` objects. This file drives it from the *recorded payloads*
through the real adapters, so a regression anywhere in the chain -- a field
alias change that drops the body text, a normalisation step that eats the
"wholly-owned" phrasing -- fails here even though each layer's own tests pass.
"""

from __future__ import annotations

from datetime import date

from conftest import FakeResponse, FakeSession
from scanner.classify import EventType, Tier, classify_all, coverage_summary
from scanner.config import Config
from scanner.ingest import run_ingestion
from scanner.sources.bse import BSEAnnouncementSource
from scanner.sources.nse import NSEAnnouncementSource

DAY = date(2026, 7, 29)


def _bse(bse_pages):
    def handler(url, params):
        page = int((params or {}).get("pageno", 1))
        if page <= len(bse_pages):
            return FakeResponse(bse_pages[page - 1])
        return FakeResponse({"Table": [], "Table1": [{"ROWCNT": 6}]})

    return BSEAnnouncementSource(session=FakeSession(handler), page_size_hint=4)


def _nse(nse_rows):
    def handler(url, params):
        if "api/" in url:
            return FakeResponse(nse_rows)
        return FakeResponse(None, status_code=200, text="<html/>")

    return NSEAnnouncementSource(session=FakeSession(handler))


def classified(bse_pages, nse_rows):
    run = run_ingestion(Config(), DAY, DAY, sources=[_bse(bse_pages), _nse(nse_rows)])
    assert run.complete
    return classify_all(run.announcements)


# -- the calibration case, all the way through ------------------------------


def test_calibration_case_is_tier_c_from_both_exchanges(bse_pages, nse_rows):
    """The acceptance criterion for Layer 2, driven from raw payloads.

    NTPC files the same in-principle merger of wholly-owned step-down
    subsidiaries on both exchanges, in different words and under different
    category vocabularies. Both must land in Tier C.
    """
    items = classified(bse_pages, nse_rows)
    reorgs = [i for i in items if i.classification.is_wholly_owned_internal_reorg]
    assert {i.announcement.source for i in reorgs} == {"BSE", "NSE"}
    assert len(reorgs) == 2
    for item in reorgs:
        assert item.classification.tier is Tier.C
        assert item.classification.event_type is EventType.INTERNAL_REORG_WOS
        assert item.classification.is_value_event is False
        assert item.classification.confidence >= 0.95


def test_no_scheme_of_arrangement_row_leaks_into_tier_a(bse_pages, nse_rows):
    """The exact false positive the brief calls out."""
    for item in classified(bse_pages, nse_rows):
        if "scheme of arrangement" in item.announcement.subcategory.lower():
            assert item.classification.tier is Tier.C, item.announcement.headline


# -- the rest of the day ----------------------------------------------------


def test_real_value_events_survive_the_filter(bse_pages, nse_rows):
    """Suppressing noise must not suppress the order win and rating upgrade."""
    by_type: dict[EventType, set[str]] = {}
    for item in classified(bse_pages, nse_rows):
        by_type.setdefault(item.classification.event_type, set()).add(
            item.announcement.nse_symbol or item.announcement.bse_scrip_code or ""
        )

    assert "RELIANCE" in by_type[EventType.ORDER_WIN]
    assert "500325" in by_type[EventType.ORDER_WIN]
    assert "SBIN" in by_type[EventType.RATING_ACTION]
    assert "TATAMOTORS" in by_type[EventType.MANAGEMENT_CHANGE]


def test_procedural_rows_are_all_suppressed(bse_pages, nse_rows):
    noise_types = {
        EventType.BOARD_MEETING,
        EventType.TRADING_WINDOW,
        EventType.NEWSPAPER_PUBLICATION,
        EventType.SHARE_CERTIFICATE_RTA,
        EventType.INTERNAL_REORG_WOS,
    }
    for item in classified(bse_pages, nse_rows):
        if item.classification.event_type in noise_types:
            assert item.classification.tier is Tier.C


def test_the_fixture_day_is_fully_understood(bse_pages, nse_rows):
    """No unknowns on this day -- a regression in the rule table shows up here."""
    summary = coverage_summary(classified(bse_pages, nse_rows))
    assert summary["total"] == 12
    assert summary["unknown"] == 0
    assert summary["tier_counts"]["A"] == 5
    assert summary["tier_counts"]["C"] == 7
    assert summary["value_events"] == 5


def test_classification_does_not_mutate_the_ingested_records(bse_pages, nse_rows):
    """Exchange codes must stay verbatim through Layer 2."""
    run = run_ingestion(Config(), DAY, DAY, sources=[_bse(bse_pages), _nse(nse_rows)])
    before = [(a.category, a.subcategory, a.headline) for a in run.announcements]
    classify_all(run.announcements)
    after = [(a.category, a.subcategory, a.headline) for a in run.announcements]
    assert before == after
    assert any(sub == "Award of Order / Receipt of Order" for _, sub, _ in after)
    assert any(sub == "Trading Window-XBRL" for _, sub, _ in after)
