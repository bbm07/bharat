from __future__ import annotations

from datetime import date

import pytest
import requests

from conftest import FakeResponse, FakeSession
from scanner.models import IST
from scanner.sources.base import SourceStatus
from scanner.sources.bse import BSEAnnouncementSource

DAY = date(2026, 7, 29)


def paging_session(pages: list) -> FakeSession:
    """Serve page N from ``pages``; an out-of-range page returns an empty Table."""

    def handler(url, params):
        page = int((params or {}).get("pageno", 1))
        if page <= len(pages):
            return FakeResponse(pages[page - 1])
        return FakeResponse({"Table": [], "Table1": [{"ROWCNT": 6}]})

    return FakeSession(handler)


def fetch_all(pages: list, **kw):
    source = BSEAnnouncementSource(session=paging_session(pages), page_size_hint=4, **kw)
    return source.fetch(DAY, DAY)


def test_pulls_every_page(bse_pages):
    result = fetch_all(bse_pages)
    assert result.status is SourceStatus.OK
    assert result.count == 6
    assert result.pages_fetched == 2
    assert result.unparsed == []


def test_request_params_match_bse_contract(bse_pages):
    session = paging_session(bse_pages)
    BSEAnnouncementSource(session=session, page_size_hint=4).fetch(DAY, date(2026, 7, 30))
    _, params = session.calls[0]
    assert params["strPrevDate"] == "20260729"
    assert params["strToDate"] == "20260730"
    assert params["strType"] == "C"
    assert params["strCat"] == "-1"


def test_normalisation_of_an_order_win(bse_pages):
    ann = next(a for a in fetch_all(bse_pages).announcements if a.bse_scrip_code == "500325")
    assert ann.source == "BSE"
    assert ann.source_id == "8f2b1c44-1a55-4d0e-9c31-77aa10ce4001"
    assert ann.company_name == "Reliance Industries Ltd"
    assert ann.disclosed_at.tzinfo is not None
    assert ann.disclosed_at.utcoffset() == IST.utcoffset(None)
    assert "4,250 Crore" in ann.headline
    assert ann.attachment_url.endswith("/AttachLive/8f2b1c44_1a55_4d0e.pdf")
    assert ann.attachment_size_bytes == 284511
    assert ann.source_reliability == 1.0


def test_exchange_category_codes_are_preserved_verbatim(bse_pages):
    """Layer 2 tiers off these strings, so they must not be cleaned or cased."""
    by_scrip = {a.bse_scrip_code: a for a in fetch_all(bse_pages).announcements}
    assert (by_scrip["500325"].category, by_scrip["500325"].subcategory) == (
        "Company Update",
        "Award of Order / Receipt of Order",
    )
    assert by_scrip["532555"].subcategory == "Scheme of Arrangement"
    assert by_scrip["500510"].subcategory == "Board Meeting Intimation"
    assert by_scrip["532540"].subcategory == "Trading Window-XBRL"


def test_calibration_case_is_ingested_with_the_text_layer2_needs(bse_pages):
    """The wholly-owned step-down merger must reach Layer 2 intact.

    Layer 1 does not classify -- but if the phrases that mark this as an internal
    reorg were dropped in normalisation, no downstream classifier could tier it
    as noise. This asserts the evidence survives.
    """
    ann = next(a for a in fetch_all(bse_pages).announcements if a.bse_scrip_code == "532555")
    text = f"{ann.headline} {ann.body}".lower()
    assert "wholly-owned step-down subsidiaries" in text
    assert "no impact on consolidated financials" in text
    assert "internal reorganisation" in text
    assert ann.subcategory == "Scheme of Arrangement"


def test_row_without_attachment_has_no_attachment_url(bse_pages):
    ann = next(a for a in fetch_all(bse_pages).announcements if a.bse_scrip_code == "532540")
    assert ann.attachment_url is None
    # still needs a clickable link for the report
    assert ann.source_url


def test_raw_payload_is_retained(bse_pages):
    ann = fetch_all(bse_pages).announcements[0]
    assert ann.raw["NEWSID"] == ann.source_id
    assert "CRITICALNEWS" in ann.raw  # unmapped fields survive for later use


def test_repeated_rows_are_deduped():
    page = {"Table": [{"NEWSID": "dup-1", "HEADLINE": "x"}] * 3, "Table1": [{"ROWCNT": 1}]}
    result = fetch_all([page])
    assert result.count == 1


def test_field_alias_fallback_when_bse_renames_a_field():
    """A renamed field should cost one column, not the whole pull."""
    page = {
        "Table": [
            {
                "NEWS_ID": "alias-1",
                "SCRIP_CODE": 500325,
                "COMPANYNAME": "Reliance Industries Ltd",
                "SUBJECT": "Receipt of Order",
                "CATEGORY": "Company Update",
                "SUB_CATEGORY": "Award of Order / Receipt of Order",
                "NEWS_DT": "2026-07-29T15:42:11",
            }
        ],
        "Table1": [{"ROWCNT": 1}],
    }
    ann = fetch_all([page]).announcements[0]
    assert ann.source_id == "alias-1"
    assert ann.bse_scrip_code == "500325"
    assert ann.headline == "Receipt of Order"
    assert ann.subcategory == "Award of Order / Receipt of Order"


def test_unrecognisable_row_is_quarantined_not_dropped_silently():
    page = {"Table": [{"SOMETHING_ELSE": 1}, {"NEWSID": "ok-1", "HEADLINE": "real"}], "Table1": [{"ROWCNT": 2}]}
    result = fetch_all([page])
    assert result.count == 1
    assert len(result.unparsed) == 1
    assert result.status is SourceStatus.OK


# -- graceful degradation ---------------------------------------------------


def test_network_failure_is_reported_as_failed_never_as_empty():
    def handler(url, params):
        raise requests.ConnectionError("connection reset")

    result = BSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED
    assert result.ok is False
    assert result.count == 0
    assert "connection reset" in result.error


def test_http_500_is_reported_as_failed():
    def handler(url, params):
        return FakeResponse(None, status_code=500, text="server error")

    result = BSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED


def test_html_error_page_is_a_failure_not_zero_announcements():
    def handler(url, params):
        return FakeResponse(None, status_code=200, text="<html><body>Service Unavailable</body></html>")

    result = BSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED
    assert "non-JSON" in result.error


def test_genuinely_empty_day_is_ok_with_zero_rows():
    """A holiday must be distinguishable from a broken fetch."""

    def handler(url, params):
        return FakeResponse({"Table": [], "Table1": [{"ROWCNT": 0}]})

    result = BSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.OK
    assert result.count == 0


def test_partial_pages_are_kept_but_run_marked_failed(bse_pages):
    """Page 1 succeeds, page 2 dies: keep the rows, flag the range incomplete."""
    calls = {"n": 0}

    def handler(url, params):
        calls["n"] += 1
        if int((params or {}).get("pageno", 1)) == 1:
            return FakeResponse(bse_pages[0])
        raise requests.Timeout("read timeout")

    result = BSEAnnouncementSource(session=FakeSession(handler), page_size_hint=4).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED
    assert result.count == 4  # page 1's rows are not thrown away
    assert "read timeout" in result.error


def test_pagination_stops_when_bse_echoes_the_last_page(bse_pages):
    """BSE repeats the final page instead of returning empty; must not spin."""

    def handler(url, params):
        return FakeResponse(bse_pages[0])  # always the same page

    source = BSEAnnouncementSource(session=FakeSession(handler), page_size_hint=4, max_pages=30)
    result = source.fetch(DAY, DAY)
    assert result.status is SourceStatus.OK
    assert result.count == 4
    assert result.pages_fetched <= 3


def test_transient_failure_is_retried_then_succeeds(bse_pages, no_backoff_sleep):
    attempts = {"n": 0}

    def handler(url, params):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return FakeResponse(None, status_code=503, text="busy")
        return FakeResponse({"Table": bse_pages[0]["Table"], "Table1": [{"ROWCNT": 4}]})

    result = BSEAnnouncementSource(session=FakeSession(handler), page_size_hint=4).fetch(DAY, DAY)
    assert result.status is SourceStatus.OK
    assert result.count == 4
    assert attempts["n"] == 2
    assert no_backoff_sleep, "a transient failure should back off before retrying"


def test_proxy_denial_fails_fast_without_retrying(no_backoff_sleep):
    """A proxy refusing the tunnel is policy, not a hiccup -- don't hammer it."""
    attempts = {"n": 0}

    def handler(url, params):
        attempts["n"] += 1
        raise requests.exceptions.ProxyError("Tunnel connection failed: 403 Forbidden")

    result = BSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED
    assert attempts["n"] == 1
    assert no_backoff_sleep == []
    assert "egress-policy denial" in result.error


def test_permanent_rejection_is_not_retried():
    """403 is an answer. Retrying it wastes time and looks like scraping."""
    attempts = {"n": 0}

    def handler(url, params):
        attempts["n"] += 1
        return FakeResponse(None, status_code=403, text="forbidden")

    result = BSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED
    assert attempts["n"] == 1
