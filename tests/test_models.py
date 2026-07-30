from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from scanner.models import FLAT_COLUMNS, IST, Announcement
from scanner.utils.dates import parse_exchange_datetime, to_bse_date, to_nse_date


def make(**kw) -> Announcement:
    base = dict(
        source="BSE",
        source_id="abc-123",
        source_reliability=1.0,
        company_name="Reliance Industries Ltd",
        headline="Receipt of order",
    )
    base.update(kw)
    return Announcement(**base)


def test_whitespace_is_squashed():
    ann = make(company_name="  Reliance\r\n Industries\tLtd  ", headline="Order\n\nwin")
    assert ann.company_name == "Reliance Industries Ltd"
    assert ann.headline == "Order win"


def test_symbol_and_isin_normalised():
    ann = make(nse_symbol=" reliance ", isin=" ine002a01018 ", bse_scrip_code=" 500325 ")
    assert ann.nse_symbol == "RELIANCE"
    assert ann.isin == "INE002A01018"
    assert ann.bse_scrip_code == "500325"


def test_fetched_at_defaults_to_utc_now():
    ann = make()
    assert ann.fetched_at is not None
    assert ann.fetched_at.tzinfo is not None


def test_dedupe_key_is_stable_and_source_scoped():
    a, b = make(), make()
    assert a.dedupe_key == b.dedupe_key
    assert make(source="NSE").dedupe_key != a.dedupe_key
    assert make(source_id="other").dedupe_key != a.dedupe_key


def test_content_fingerprint_matches_across_sources():
    """The same filing on BSE and NSE must share a fingerprint."""
    when = datetime(2026, 7, 29, 15, 42, tzinfo=IST)
    bse = make(source="BSE", source_id="1", isin="INE002A01018", disclosed_at=when, headline="Receipt of Order!")
    nse = make(source="NSE", source_id="2", isin="INE002A01018", disclosed_at=when, headline="receipt of order")
    assert bse.dedupe_key != nse.dedupe_key
    assert bse.content_fingerprint == nse.content_fingerprint


def test_content_fingerprint_does_not_match_when_boilerplate_differs():
    """Documents the known limitation rather than pretending it is solved.

    BSE prefixes its own wording, so the same filing on the two exchanges often
    fingerprints differently. Downstream code must treat a non-match as
    inconclusive, not as proof the filings are distinct.
    """
    when = datetime(2026, 7, 29, 15, 42, tzinfo=IST)
    bse = make(source="BSE", source_id="1", isin="INE002A01018", disclosed_at=when,
               headline="Reliance Industries Ltd has informed the Exchange regarding receipt of an order")
    nse = make(source="NSE", source_id="2", isin="INE002A01018", disclosed_at=when,
               headline="Reliance Industries Limited has received an order")
    assert bse.content_fingerprint != nse.content_fingerprint


def test_content_fingerprint_differs_across_days():
    a = make(isin="INE002A01018", disclosed_at=datetime(2026, 7, 29, tzinfo=IST))
    b = make(isin="INE002A01018", disclosed_at=datetime(2026, 7, 30, tzinfo=IST))
    assert a.content_fingerprint != b.content_fingerprint


def test_to_dict_serialises_times_and_can_drop_raw():
    ann = make(disclosed_at=datetime(2026, 7, 29, 15, 42, tzinfo=IST), raw={"NEWSID": "abc-123"})
    full = ann.to_dict()
    assert full["disclosed_at"].startswith("2026-07-29T15:42:00+05:30")
    assert full["raw"] == {"NEWSID": "abc-123"}
    assert "dedupe_key" in full and "content_fingerprint" in full

    flat = ann.to_dict(include_raw=False)
    assert "raw" not in flat
    # every flat column must be populated by to_dict, or the CSV silently blanks
    assert set(FLAT_COLUMNS) <= set(flat)


def test_ist_is_plus_530_without_dst():
    assert IST.utcoffset(None) == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize(
    "text",
    [
        "2026-07-29T15:42:11.000",
        "2026-07-29T15:42:11",
        "2026-07-29 15:42:11",
        "29-07-2026 15:42:11",
        "29 Jul 2026 15:42:11",
        "29-Jul-2026 15:42:11",
    ],
)
def test_parse_exchange_datetime_formats(text):
    parsed = parse_exchange_datetime(text)
    assert parsed == datetime(2026, 7, 29, 15, 42, 11, tzinfo=IST)


def test_parse_exchange_datetime_assumes_ist_for_naive_values():
    assert parse_exchange_datetime("2026-07-29").utcoffset() == timedelta(hours=5, minutes=30)


def test_parse_exchange_datetime_preserves_explicit_offset():
    parsed = parse_exchange_datetime("2026-07-29T10:12:11+00:00")
    assert parsed.utcoffset() == timedelta(0)


@pytest.mark.parametrize("junk", [None, "", "   ", "-", "null", "not a date", "nan"])
def test_parse_exchange_datetime_returns_none_for_junk(junk):
    assert parse_exchange_datetime(junk) is None


def test_exchange_date_formats():
    d = datetime(2026, 7, 29).date()
    assert to_bse_date(d) == "20260729"
    assert to_nse_date(d) == "29-07-2026"
