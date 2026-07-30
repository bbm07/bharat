from __future__ import annotations

from datetime import date

import requests

from conftest import FakeResponse, FakeSession
from scanner.sources.base import SourceStatus
from scanner.sources.nse import API_URL, NSEAnnouncementSource, _date_windows

DAY = date(2026, 7, 29)


def ok_session(rows) -> FakeSession:
    def handler(url, params):
        if "api/" in url:
            return FakeResponse(rows)
        return FakeResponse(None, status_code=200, text="<html>bootstrap</html>")

    return FakeSession(handler)


def test_pulls_and_normalises(nse_rows):
    result = NSEAnnouncementSource(session=ok_session(nse_rows)).fetch(DAY, DAY)
    assert result.status is SourceStatus.OK
    assert result.count == 6


def test_handshake_runs_before_the_api_call(nse_rows):
    session = ok_session(nse_rows)
    NSEAnnouncementSource(session=session).fetch(DAY, DAY)
    urls = [u for u, _ in session.calls]
    assert "api/corporate-announcements" not in urls[0]
    assert any("api/corporate-announcements" in u for u in urls)


def test_handshake_is_not_repeated_per_window(nse_rows):
    session = ok_session(nse_rows)
    NSEAnnouncementSource(session=session, max_range_days=1).fetch(date(2026, 7, 27), DAY)
    html_calls = [u for u, _ in session.calls if "api/" not in u]
    api_calls = [u for u, _ in session.calls if "api/" in u]
    assert len(api_calls) == 3  # one per day-window
    assert len(html_calls) == 2  # home + bootstrap, once


def test_request_params_use_nse_date_format(nse_rows):
    session = ok_session(nse_rows)
    NSEAnnouncementSource(session=session).fetch(DAY, DAY)
    params = next(p for u, p in session.calls if u == API_URL)
    assert params["from_date"] == "29-07-2026"
    assert params["to_date"] == "29-07-2026"
    assert params["index"] == "equities"


def test_symbol_isin_and_attachment(nse_rows):
    anns = NSEAnnouncementSource(session=ok_session(nse_rows)).fetch(DAY, DAY).announcements
    rel = next(a for a in anns if a.nse_symbol == "RELIANCE")
    assert rel.isin == "INE002A01018"
    assert rel.company_name == "Reliance Industries Limited"
    assert rel.attachment_url.endswith("RELIANCE_29072026154211_Order.pdf")
    assert rel.source_url == rel.attachment_url
    assert rel.disclosed_at.isoformat().startswith("2026-07-29T15:42:11+05:30")


def test_file_size_parsed_from_human_string(nse_rows):
    anns = NSEAnnouncementSource(session=ok_session(nse_rows)).fetch(DAY, DAY).announcements
    rel = next(a for a in anns if a.nse_symbol == "RELIANCE")
    assert rel.attachment_size_bytes == 278 * 1024
    zom = next(a for a in anns if a.nse_symbol == "ZOMATO")
    assert zom.attachment_size_bytes is None  # "-" is not a size


def test_missing_seq_id_still_yields_a_stable_id(nse_rows):
    """Re-pulling the same day must not duplicate a row that has no seq_id."""
    first = NSEAnnouncementSource(session=ok_session(nse_rows)).fetch(DAY, DAY).announcements
    second = NSEAnnouncementSource(session=ok_session(nse_rows)).fetch(DAY, DAY).announcements
    zom_a = next(a for a in first if a.nse_symbol == "ZOMATO")
    zom_b = next(a for a in second if a.nse_symbol == "ZOMATO")
    assert zom_a.dedupe_key == zom_b.dedupe_key


def test_industry_does_not_leak_into_subcategory(nse_rows):
    """Layer 2 tiers off category/subcategory; an industry string there is noise."""
    anns = NSEAnnouncementSource(session=ok_session(nse_rows)).fetch(DAY, DAY).announcements
    tm = next(a for a in anns if a.nse_symbol == "TATAMOTORS")
    assert tm.category == "Change in Directors/ Key Managerial Personnel"
    assert tm.subcategory == "Change in Management"
    assert tm.industry == "Passenger Cars & Utility Vehicles"
    assert not any(a.subcategory == a.industry for a in anns)


def test_calibration_case_text_survives(nse_rows):
    ann = next(
        a
        for a in NSEAnnouncementSource(session=ok_session(nse_rows)).fetch(DAY, DAY).announcements
        if a.nse_symbol == "NTPC"
    )
    text = ann.headline.lower()
    assert "wholly-owned step-down subsidiaries" in text
    assert "no impact on consolidated financials" in text
    assert ann.category == "Scheme of Arrangement"


def test_long_range_is_chunked(nse_rows):
    session = ok_session(nse_rows)
    NSEAnnouncementSource(session=session, max_range_days=30).fetch(date(2026, 1, 1), date(2026, 3, 31))
    api_calls = [p for u, p in session.calls if u == API_URL]
    assert len(api_calls) == 3
    assert api_calls[0]["from_date"] == "01-01-2026"
    assert api_calls[-1]["to_date"] == "31-03-2026"


def test_date_windows_cover_the_range_without_overlap():
    windows = list(_date_windows(date(2026, 1, 1), date(2026, 1, 10), 4))
    assert windows == [
        (date(2026, 1, 1), date(2026, 1, 4)),
        (date(2026, 1, 5), date(2026, 1, 8)),
        (date(2026, 1, 9), date(2026, 1, 10)),
    ]


def test_single_day_window():
    assert list(_date_windows(DAY, DAY, 30)) == [(DAY, DAY)]


# -- graceful degradation ---------------------------------------------------


def test_expired_cookie_triggers_one_rehandshake_then_succeeds(nse_rows):
    """NSE 401s when cookies lapse; recover without failing the pull."""
    state = {"api_calls": 0}

    def handler(url, params):
        if "api/" in url:
            state["api_calls"] += 1
            if state["api_calls"] == 1:
                return FakeResponse(None, status_code=401, text="unauthorised")
            return FakeResponse(nse_rows)
        return FakeResponse(None, status_code=200, text="<html>bootstrap</html>")

    result = NSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.OK
    assert result.count == 6
    assert state["api_calls"] == 2


def test_persistent_401_fails_the_source(nse_rows):
    def handler(url, params):
        if "api/" in url:
            return FakeResponse(None, status_code=401, text="unauthorised")
        return FakeResponse(None, status_code=200, text="<html>bootstrap</html>")

    result = NSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED
    assert result.count == 0


def test_failed_handshake_is_a_failure_not_an_empty_day():
    def handler(url, params):
        raise requests.ConnectionError("dns failure")

    result = NSEAnnouncementSource(session=FakeSession(handler)).fetch(DAY, DAY)
    assert result.status is SourceStatus.FAILED
    assert "dns failure" in result.error


def test_empty_list_from_nse_is_a_valid_quiet_day():
    result = NSEAnnouncementSource(session=ok_session([])).fetch(DAY, DAY)
    assert result.status is SourceStatus.OK
    assert result.count == 0


def test_failure_in_a_later_window_keeps_earlier_rows(nse_rows):
    state = {"n": 0}

    def handler(url, params):
        if "api/" not in url:
            return FakeResponse(None, status_code=200, text="<html/>")
        state["n"] += 1
        if state["n"] == 1:
            return FakeResponse(nse_rows)
        raise requests.Timeout("read timeout")

    result = NSEAnnouncementSource(session=FakeSession(handler), max_range_days=1).fetch(date(2026, 7, 28), DAY)
    assert result.status is SourceStatus.FAILED
    assert result.count == 6
