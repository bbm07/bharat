from __future__ import annotations

from datetime import datetime

import pytest

from scanner.classify import classify_all
from scanner.models import IST, Announcement
from scanner.score import Fundamentals, FundamentalsStore, score_all
from scanner.watchlist import Watchlist, split_feed


def ann(headline="Received an order worth Rs. 4,250 Crore.",
        subcategory="Award of Order / Receipt of Order", **kw) -> Announcement:
    base = dict(
        source="NSE",
        source_id="s-1",
        source_reliability=1.0,
        company_name="Test Ltd",
        disclosed_at=datetime(2026, 7, 29, 15, 0, tzinfo=IST),
    )
    base.update(kw)
    return Announcement(headline=headline, subcategory=subcategory, **base)


# ===========================================================================
# Entry classification
# ===========================================================================


def test_entries_are_classified_by_shape():
    watchlist = Watchlist.from_entries(["RELIANCE", "INE002A01018", "500325", "lt"])
    assert watchlist.symbols == {"RELIANCE", "LT"}
    assert watchlist.isins == {"INE002A01018"}
    assert watchlist.scrip_codes == {"500325"}
    assert len(watchlist) == 4


def test_blank_entries_are_dropped():
    assert Watchlist.from_entries(["", "  ", "RELIANCE"]).symbols == {"RELIANCE"}


def test_empty_watchlist():
    assert Watchlist.from_entries([]).is_empty is True
    assert Watchlist.from_entries(["RELIANCE"]).is_empty is False


# ===========================================================================
# Matching
# ===========================================================================


def test_matches_by_nse_symbol():
    watchlist = Watchlist.from_entries(["RELIANCE"])
    assert watchlist.matches(ann(nse_symbol="RELIANCE")) is True
    assert watchlist.matches(ann(nse_symbol="TCS")) is False


def test_matches_case_insensitively():
    assert Watchlist.from_entries(["reliance"]).matches(ann(nse_symbol="RELIANCE")) is True


def test_matches_by_isin_and_scrip_code():
    watchlist = Watchlist.from_entries(["INE002A01018", "532555"])
    assert watchlist.matches(ann(nse_symbol="X", isin="INE002A01018")) is True
    assert watchlist.matches(ann(nse_symbol=None, bse_scrip_code="532555")) is True


def test_bse_row_matches_a_symbol_watchlist_via_the_store():
    """The trap this layer exists for.

    BSE announcements carry a scrip code and no NSE symbol. A watchlist of
    symbols would silently drop every BSE filing -- and BSE is the source with
    the richer category codes.
    """
    watchlist = Watchlist.from_entries(["RELIANCE"])
    bse_row = ann(nse_symbol=None, bse_scrip_code="500325", isin=None)

    # Without a cross-reference there is nothing to match on.
    assert watchlist.matches(bse_row) is False

    store = FundamentalsStore([
        Fundamentals(symbol="RELIANCE", isin="INE002A01018", bse_scrip_code="500325")
    ])
    assert watchlist.matches(bse_row, store) is True


def test_store_cross_reference_works_in_both_directions():
    """An NSE row matches a scrip-code watchlist entry too."""
    store = FundamentalsStore([
        Fundamentals(symbol="RELIANCE", isin="INE002A01018", bse_scrip_code="500325")
    ])
    watchlist = Watchlist.from_entries(["500325"])
    assert watchlist.matches(ann(nse_symbol="RELIANCE", bse_scrip_code=None), store) is True


def test_store_does_not_create_false_matches():
    store = FundamentalsStore([
        Fundamentals(symbol="RELIANCE", isin="INE002A01018", bse_scrip_code="500325"),
        Fundamentals(symbol="TCS", isin="INE467B01029", bse_scrip_code="532540"),
    ])
    watchlist = Watchlist.from_entries(["RELIANCE"])
    assert watchlist.matches(ann(nse_symbol=None, bse_scrip_code="532540"), store) is False


def test_unresolved_entries_are_surfaced():
    """A typo'd ticker silently matches nothing; the user should be told."""
    store = FundamentalsStore([Fundamentals(symbol="RELIANCE")])
    watchlist = Watchlist.from_entries(["RELIANCE", "RELAINCE", "999999"])
    unresolved = watchlist.unresolved_entries(store)
    assert "RELAINCE" in unresolved
    assert "999999" in unresolved
    assert "RELIANCE" not in unresolved


def test_unresolved_entries_is_empty_without_a_store():
    """No store means we cannot judge -- do not report false problems."""
    assert Watchlist.from_entries(["ANYTHING"]).unresolved_entries(None) == []


# ===========================================================================
# Splitting the feed
# ===========================================================================


def build_scored(store=None):
    items = classify_all([
        ann(nse_symbol="RELIANCE", source_id="a"),
        ann(nse_symbol="TCS", source_id="b"),
        ann(nse_symbol="LT", source_id="c",
            headline="Resignation of the Chief Financial Officer.",
            subcategory="Change in Management"),
        ann(nse_symbol="TCS", source_id="d",
            headline="Intimation of board meeting.", subcategory="Board Meeting Intimation"),
        ann(nse_symbol="ZZZ", source_id="e", headline="Please find enclosed.", subcategory=""),
    ])
    return score_all(items, store)


def test_split_separates_watchlist_from_market_wide():
    scored = build_scored()
    feed = split_feed(scored, Watchlist.from_entries(["RELIANCE", "LT"]))
    assert {i.announcement.nse_symbol for i in feed.watchlist} == {"RELIANCE", "LT"}
    assert {i.announcement.nse_symbol for i in feed.market_wide} == {"TCS"}


def test_split_ranks_each_section_by_absolute_score():
    scored = build_scored()
    feed = split_feed(scored, Watchlist.from_entries(["RELIANCE", "LT"]))
    for section in (feed.watchlist, feed.market_wide):
        values = [i.score.abs_value for i in section]
        assert values == sorted(values, reverse=True)


def test_ranking_is_by_absolute_score_so_negatives_can_lead():
    """A -48 must outrank a +13; direction is not a tiebreak."""
    scored = build_scored()
    feed = split_feed(scored, Watchlist.from_entries(["RELIANCE", "LT"]))
    top = feed.watchlist[0]
    assert top.score.value < 0
    assert top.announcement.nse_symbol == "LT"


def test_noise_and_unjudged_never_enter_either_section():
    scored = build_scored()
    feed = split_feed(scored, Watchlist.from_entries(["TCS", "ZZZ"]))
    ranked_ids = {i.announcement.source_id for i in feed.watchlist + feed.market_wide}
    assert "d" not in ranked_ids  # board meeting, Tier C
    assert "e" not in ranked_ids  # unknown
    assert len(feed.suppressed) == 2


def test_suppressed_count_lets_the_report_state_what_it_dropped():
    scored = build_scored()
    feed = split_feed(scored, Watchlist.from_entries([]))
    counts = feed.counts()
    assert counts["suppressed"] == 2
    assert counts["watchlist"] == 0
    assert counts["market_wide"] == feed.total_ranked


def test_needs_review_is_collected_across_sections():
    scored = build_scored()
    feed = split_feed(scored, Watchlist.from_entries(["ZZZ"]))
    assert any(i.announcement.source_id == "e" for i in feed.needs_review)


def test_empty_watchlist_puts_everything_in_market_wide():
    scored = build_scored()
    feed = split_feed(scored, Watchlist.from_entries([]))
    assert feed.watchlist == []
    assert len(feed.market_wide) == feed.total_ranked


def test_split_uses_the_store_for_bse_rows():
    store = FundamentalsStore([
        Fundamentals(symbol="RELIANCE", bse_scrip_code="500325", annual_revenue=1005000.0)
    ])
    items = classify_all([ann(nse_symbol=None, bse_scrip_code="500325", source="BSE")])
    feed = split_feed(score_all(items, store), Watchlist.from_entries(["RELIANCE"]), store)
    assert len(feed.watchlist) == 1
    assert feed.market_wide == []
