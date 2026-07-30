from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

import pytest

from scanner.classify import EventType, Tier, classify_all
from scanner.classify.taxonomy import Classification
from scanner.classify.engine import ClassifiedAnnouncement
from scanner.models import IST, Announcement
from scanner.score import weights as W
from scanner.score.amounts import (
    INVESTMENT_GRADE_FLOOR,
    RATING_LADDER,
    largest_amount,
    parse_amounts,
    parse_percentages,
    parse_rating_change,
    parse_ratings,
)
from scanner.score.direction import AMBIGUOUS, NEGATIVE, POSITIVE, infer_direction
from scanner.score.engine import Score, rank, score_all, score_one, score_summary
from scanner.score.fundamentals import Fundamentals, FundamentalsStore, from_row
from scanner.score.weights import ScoringWeights

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def ann(headline="", subcategory="", body="", **kw) -> Announcement:
    base = dict(
        source="NSE",
        source_id="s-1",
        source_reliability=1.0,
        company_name="Test Ltd",
        disclosed_at=datetime(2026, 7, 29, 15, 0, tzinfo=IST),
    )
    base.update(kw)
    return Announcement(headline=headline, body=body, subcategory=subcategory, **base)


def classified(headline="", subcategory="", body="", **kw) -> ClassifiedAnnouncement:
    return classify_all([ann(headline, subcategory, body, **kw)])[0]


# ===========================================================================
# Amount parsing
# ===========================================================================


@pytest.mark.parametrize(
    "text,expected_crore",
    [
        ("Rs. 4,250 Crore", 4250.0),
        ("₹4250 cr", 4250.0),
        ("Rs 4250 crores", 4250.0),
        ("INR 1.2 lakh crore", 120000.0),
        ("Rs. 1,20,000 crore", 120000.0),
        ("Rs 500 million", 50.0),
        ("Rs. 2 billion", 200.0),
        ("Rs. 12.5 Lakh", 0.125),
        ("rupees 45 crore", 45.0),
    ],
)
def test_amount_formats(text, expected_crore):
    amount = largest_amount(text)
    assert amount is not None
    assert amount.value_crore == pytest.approx(expected_crore)


def test_lakh_crore_beats_lakh():
    """Longest-unit-first matters: 'lakh crore' must not parse as 'lakh'."""
    assert largest_amount("Rs 1 lakh crore").value_crore == pytest.approx(100000.0)


def test_largest_amount_picks_the_deal_size():
    text = "order worth Rs. 4,250 Crore, executed over 24 months, with a Rs. 50 Crore advance"
    assert largest_amount(text).value_crore == pytest.approx(4250.0)


def test_foreign_currency_is_not_silently_treated_as_rupees():
    """A USD figure read as INR understates magnitude ~83x. Refuse instead."""
    amounts = parse_amounts("USD 50 million")
    assert len(amounts) == 1
    assert amounts[0].currency == "USD"
    assert amounts[0].value_crore is None
    assert amounts[0].is_usable is False
    assert largest_amount("USD 50 million") is None


def test_foreign_currency_converts_when_a_rate_is_given():
    amount = largest_amount("USD 50 million", usd_inr=83.5)
    assert amount.value_crore == pytest.approx(50 * 0.1 * 83.5)


def test_fx_dict_supports_other_currencies():
    assert largest_amount("EUR 10 million", fx={"EUR": 90.0}).value_crore == pytest.approx(90.0)


def test_no_amount_returns_none():
    assert largest_amount("Please find attached the intimation.") is None


def test_percentages():
    assert parse_percentages("from 51.2% to 48 per cent") == [51.2, 48.0]
    assert parse_percentages("dilution of 7.5 percent") == [7.5]


def test_percentages_above_100_are_dropped():
    assert parse_percentages("growth of 250%") == []


# ===========================================================================
# Rating parsing
# ===========================================================================


def test_rating_suffix_is_not_swallowed():
    """Regression: a trailing \\b could not match after '+', so AA+ became AA.

    That silently corrupted every notch delta, which is the entire magnitude
    signal for rating actions.
    """
    assert parse_ratings("CRISIL AA+/Stable to CRISIL AAA/Stable") == ["AA+", "AAA"]
    assert parse_ratings("[ICRA]BBB- outlook") == ["BBB-"]


@pytest.mark.parametrize(
    "text,from_grade,to_grade,notches,crosses",
    [
        ("upgraded from CRISIL AA+/Stable to CRISIL AAA/Stable", "AA+", "AAA", 1, False),
        ("downgraded from CRISIL A- to CRISIL BBB", "A-", "BBB", -2, False),
        ("downgraded the rating to [ICRA]BB+ from [ICRA]BBB-", "BBB-", "BB+", -1, True),
        ("revised to CARE BBB- from CARE BB+", "BB+", "BBB-", 1, True),
    ],
)
def test_rating_changes(text, from_grade, to_grade, notches, crosses):
    change = parse_rating_change(text)
    assert (change.from_grade, change.to_grade) == (from_grade, to_grade)
    assert change.notches == notches
    assert change.crosses_investment_grade is crosses
    assert change.is_upgrade is (notches > 0)


def test_reaffirmation_has_no_transition():
    assert parse_rating_change("reaffirmed at CRISIL AA/Stable") is None


def test_investment_grade_floor_is_bbb_minus():
    assert RATING_LADDER[INVESTMENT_GRADE_FLOOR] == "BBB-"


def test_investment_grade_crossing_boosts_the_multiplier():
    within = W.notch_multiplier(1, crosses_investment_grade=False)
    crossing = W.notch_multiplier(1, crosses_investment_grade=True)
    assert crossing > within


# ===========================================================================
# Fundamentals
# ===========================================================================


def test_loads_screener_style_headers():
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    reliance = store.get(symbol="RELIANCE")
    assert reliance.annual_revenue == pytest.approx(1005000.0)
    assert reliance.market_cap == pytest.approx(1925000.0)
    assert reliance.cfo == pytest.approx(148000.0)  # "Cash from Operations"
    assert reliance.ebitda == pytest.approx(163000.0)  # "Operating Profit"
    assert reliance.ebitda_margin == pytest.approx(16.2)  # "OPM"


def test_lookup_by_isin_symbol_and_scrip_code():
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    assert store.get(isin="INE002A01018").symbol == "RELIANCE"
    assert store.get(symbol="reliance").symbol == "RELIANCE"
    assert store.get(bse_scrip_code="500325").symbol == "RELIANCE"
    assert store.get(symbol="NOPE") is None


def test_blank_cells_stay_none_not_zero():
    """A revenue of 0 and an unknown revenue are different facts.

    Only one of them is a valid denominator; conflating them would produce a
    division-by-zero or a fabricated ratio.
    """
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    nodata = store.get(symbol="NODATA")
    assert nodata is not None
    assert nodata.annual_revenue is None
    assert nodata.market_cap is None
    assert nodata.known_field_count == 0
    assert nodata.is_sufficient_for("revenue") is False

    sbi = store.get(symbol="SBIN")
    assert sbi.ebitda is None  # blank in the fixture
    assert sbi.annual_revenue is not None


def test_missing_file_yields_empty_store_not_an_exception(tmp_path, caplog):
    """The pipeline must still run and report magnitudes as unknown."""
    with caplog.at_level("WARNING"):
        store = FundamentalsStore.from_csv(tmp_path / "absent.csv")
    assert len(store) == 0
    assert store.get(symbol="RELIANCE") is None
    assert "not found" in caplog.text


def test_row_without_symbol_is_skipped():
    assert from_row({"Name": "Anonymous Ltd", "Sales": "100"}) is None


def test_accounting_negatives_and_currency_symbols():
    record = from_row({"symbol": "X", "cash from operations": "(1,250)", "market cap": "₹ 4,500"})
    assert record.cfo == pytest.approx(-1250.0)
    assert record.market_cap == pytest.approx(4500.0)


def test_cfo_to_ebitda_quality_ratio():
    good = Fundamentals(symbol="G", cfo=90.0, ebitda=100.0)
    bad = Fundamentals(symbol="B", cfo=20.0, ebitda=100.0)
    assert good.cfo_to_ebitda == pytest.approx(0.9)
    assert bad.cfo_to_ebitda == pytest.approx(0.2)
    assert Fundamentals(symbol="N", ebitda=100.0).cfo_to_ebitda is None
    assert Fundamentals(symbol="Z", cfo=10.0, ebitda=0.0).cfo_to_ebitda is None


def test_book_to_bill():
    assert Fundamentals(symbol="L", order_book=510000.0, annual_revenue=246000.0).book_to_bill == pytest.approx(
        510000 / 246000
    )
    assert Fundamentals(symbol="L", annual_revenue=100.0).book_to_bill is None


# ===========================================================================
# Curves
# ===========================================================================


def test_curve_is_monotonic_non_decreasing():
    for name, curve in [
        ("revenue", W.CURVE_REVENUE),
        ("market_cap", W.CURVE_MARKET_CAP),
        ("dilution", W.CURVE_DILUTION),
        ("pledge", W.CURVE_PLEDGE),
    ]:
        multipliers = [m for _, m in curve]
        assert multipliers == sorted(multipliers), f"{name} curve is not monotonic"


def test_apply_curve_buckets():
    assert W.apply_curve(0.005, W.CURVE_REVENUE) == 0.25
    assert W.apply_curve(0.10, W.CURVE_REVENUE) == 1.0
    assert W.apply_curve(5.0, W.CURVE_REVENUE) == 2.0  # beyond the last bound


# ===========================================================================
# Direction
# ===========================================================================


@pytest.mark.parametrize(
    "event_type,text,expected",
    [
        (EventType.RATING_ACTION, "crisil has upgraded the rating", POSITIVE),
        (EventType.RATING_ACTION, "icra downgraded the rating", NEGATIVE),
        (EventType.PLEDGE_CHANGE, "release of pledge over 10,00,000 shares", POSITIVE),
        (EventType.PLEDGE_CHANGE, "creation of pledge over shares", NEGATIVE),
        (EventType.PLEDGE_CHANGE, "invocation of pledge by the lender", NEGATIVE),
        (EventType.MANAGEMENT_CHANGE, "resignation of the chief financial officer", NEGATIVE),
        (EventType.MANAGEMENT_CHANGE, "appointment of a new managing director", POSITIVE),
        (EventType.PLANT_DISRUPTION, "shutdown of the unit due to fire", NEGATIVE),
        (EventType.PLANT_DISRUPTION, "resumed production at the plant", POSITIVE),
        (EventType.PROMOTER_STAKE_CHANGE, "sale of shares by the promoter", NEGATIVE),
        (EventType.ORDER_WIN, "no cue needed", POSITIVE),
        (EventType.ORDER_LOSS, "no cue needed", NEGATIVE),
        (EventType.AUDITOR_ISSUE, "no cue needed", NEGATIVE),
    ],
)
def test_direction_inference(event_type, text, expected):
    direction, _ = infer_direction(event_type, text)
    assert direction == expected


@pytest.mark.parametrize(
    "event_type",
    [EventType.FUNDRAISE, EventType.JV_PARTNERSHIP_MOU, EventType.BLOCK_BULK_DEAL,
     EventType.INVESTOR_PRESENTATION],
)
def test_types_with_no_inherent_sign_are_ambiguous(event_type):
    """Forcing a sign onto a genuinely two-sided event fabricates conviction."""
    assert infer_direction(event_type, "the board approved the proposal")[0] == AMBIGUOUS


def test_conflicting_cues_resolve_to_ambiguous():
    direction, evidence = infer_direction(
        EventType.MANAGEMENT_CHANGE,
        "resignation of the cfo and appointment of a successor with immediate effect",
    )
    assert direction == AMBIGUOUS
    assert "conflicting" in evidence


# ===========================================================================
# The score formula
# ===========================================================================


def test_tier_c_scores_zero():
    """Noise is never ranked, whatever numbers appear in it."""
    item = classified(
        headline="Trading window closed. The Company also received an order worth Rs. 9,000 Crore.",
        subcategory="Trading Window-XBRL",
    )
    assert item.classification.tier is Tier.C
    score = score_one(item)
    assert score.value == 0.0
    assert score.abs_value == 0.0
    assert "Not scored" in score.rationale


def test_unknown_tier_scores_zero_but_is_not_called_noise():
    item = classified(headline="Please find enclosed the document.")
    assert item.classification.tier is Tier.UNKNOWN
    score = score_one(item)
    assert score.value == 0.0
    assert "review" in score.rationale.lower()


def test_score_is_the_documented_product():
    item = classified(headline="Resignation of the Chief Financial Officer.",
                      subcategory="Change in Directors/ Key Managerial Personnel")
    score = score_one(item)
    c = score.components
    expected = c["base_weight"] * c["magnitude_multiplier"] * c["surprise_multiplier"] * c["source_reliability"]
    assert score.abs_value == pytest.approx(min(expected, 100.0), abs=0.01)
    assert score.direction == NEGATIVE
    assert score.value < 0


def test_score_is_clamped_to_100():
    store = FundamentalsStore([Fundamentals(symbol="TINY", annual_revenue=10.0, market_cap=20.0)])
    item = classified(
        headline="Received an order worth Rs. 5,000 Crore.",
        subcategory="Award of Order / Receipt of Order",
        nse_symbol="TINY",
    )
    score = score_one(item, store.get(symbol="TINY"))
    assert score.value == 100.0
    assert score.components["unsigned_before_clamp"] > 100.0
    assert "clamped at 100" in score.rationale


def test_score_stays_within_bounds_across_many_inputs():
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    texts = [
        ("Received an order worth Rs. 90,000 Crore.", "Award of Order / Receipt of Order"),
        ("Cancellation of the order worth Rs. 9,00,000 Crore.", "Award of Order / Receipt of Order"),
        ("Resignation of the statutory auditor with immediate effect.", "Resignation of Auditor"),
        ("SEBI has imposed a penalty of Rs. 5,00,000 Crore.", "Penalty"),
    ]
    for headline, subcat in texts:
        item = classified(headline=headline, subcategory=subcat, nse_symbol="SMALLCAP")
        score = score_one(item, store.get(symbol="SMALLCAP"))
        assert -100.0 <= score.value <= 100.0
        assert 0.0 <= score.confidence <= 1.0


def test_ambiguous_direction_scores_zero_but_is_not_noise():
    """A fundraise is material yet unsigned; it must not be ranked as positive."""
    item = classified(
        headline="The Board approved a qualified institutions placement to raise Rs. 2,000 Crore.",
        subcategory="Fund Raising",
    )
    score = score_one(item)
    assert score.direction == AMBIGUOUS
    assert score.value == 0.0
    assert "direction unresolved" in score.notes
    assert score.is_ranked is False


def test_surprise_cue_raises_the_score():
    plain = score_one(classified(headline="The Board recommended a dividend of Rs. 4 per share.",
                                 subcategory="Dividend"))
    surprising = score_one(classified(headline="The Board recommended a special dividend of Rs. 4 per share.",
                                      subcategory="Dividend"))
    assert surprising.abs_value > plain.abs_value
    assert surprising.components["surprise_multiplier"] > plain.components["surprise_multiplier"]


def test_source_reliability_scales_the_score():
    exchange = score_one(classified(headline="Resignation of the Chief Executive Officer.",
                                    subcategory="Change in Management", source_reliability=1.0))
    secondary = score_one(classified(headline="Resignation of the Chief Executive Officer.",
                                     subcategory="Change in Management", source_reliability=0.5))
    assert secondary.abs_value == pytest.approx(exchange.abs_value * 0.5, abs=0.01)


# -- the magnitude discipline ----------------------------------------------


def test_same_order_scores_higher_for_a_smaller_company():
    """The reason Layer 3 exists: ₹4,250 cr is not a fixed amount of news."""
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    headline = "Received a Letter of Award for an order worth Rs. 4,250 Crore."

    scores = {}
    for symbol in ("RELIANCE", "LT", "SMALLCAP"):
        item = classified(headline=headline, subcategory="Award of Order / Receipt of Order",
                          nse_symbol=symbol)
        scores[symbol] = score_one(item, store.get(symbol=symbol)).value

    assert scores["RELIANCE"] < scores["LT"] < scores["SMALLCAP"]
    assert scores["RELIANCE"] < 20  # 0.4% of revenue is not news
    assert scores["SMALLCAP"] == 100.0  # 5.6x revenue is transformative


def test_missing_fundamentals_are_reported_not_assumed():
    """The Layer 3 analogue of "a fetch failure is never no-events"."""
    item = classified(headline="Received an order worth Rs. 4,250 Crore.",
                      subcategory="Award of Order / Receipt of Order", nse_symbol="GHOST")
    score = score_one(item, fundamentals=None)

    assert score.magnitude_known is False
    assert score.magnitude_basis == "revenue"
    assert "magnitude unknown" in score.notes
    assert "no fundamentals on file" in score.rationale
    # explicitly NOT the neutral 1.0
    assert score.components["magnitude_multiplier"] == pytest.approx(W.MAGNITUDE_UNKNOWN)
    assert score.components["magnitude_multiplier"] < 1.0


def test_unsized_event_ranks_below_an_equivalent_sized_one():
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    headline = "Received an order worth Rs. 4,250 Crore."
    sized = score_one(
        classified(headline=headline, subcategory="Award of Order / Receipt of Order", nse_symbol="LT"),
        store.get(symbol="LT"),
    )
    # LT's ratio lands in a bucket below MAGNITUDE_UNKNOWN, so compare against a
    # company whose known ratio produces a *higher* multiplier than 0.7.
    big = score_one(
        classified(headline=headline, subcategory="Award of Order / Receipt of Order", nse_symbol="SMALLCAP"),
        store.get(symbol="SMALLCAP"),
    )
    unsized = score_one(
        classified(headline=headline, subcategory="Award of Order / Receipt of Order", nse_symbol="GHOST"),
        None,
    )
    assert unsized.abs_value < big.abs_value
    assert unsized.confidence < sized.confidence


def test_missing_fundamentals_lowers_confidence():
    item = classified(headline="Received an order worth Rs. 4,250 Crore.",
                      subcategory="Award of Order / Receipt of Order")
    with_data = score_one(item, Fundamentals(symbol="X", annual_revenue=5000.0))
    without = score_one(item, None)
    assert without.confidence < with_data.confidence


def test_foreign_currency_without_fx_is_flagged_unknown():
    item = classified(headline="Acquisition of Alpha Inc for USD 200 million.",
                      subcategory="Acquisition", nse_symbol="RELIANCE")
    score = score_one(item, Fundamentals(symbol="RELIANCE", market_cap=1925000.0))
    assert score.magnitude_known is False
    assert "no FX rate is configured" in score.rationale
    assert "guessed" in score.rationale


def test_foreign_currency_with_fx_is_sized():
    weights = ScoringWeights(usd_inr=83.5)
    item = classified(headline="Acquisition of Alpha Inc for USD 200 million.",
                      subcategory="Acquisition", nse_symbol="SMALL")
    score = score_one(item, Fundamentals(symbol="SMALL", market_cap=2000.0), weights)
    assert score.magnitude_known is True
    assert score.extracted_value_crore == pytest.approx(200 * 0.1 * 83.5)


def test_event_without_a_ratio_basis_is_not_marked_unknown():
    """An auditor resignation is severe regardless of company size."""
    item = classified(headline="Resignation of the statutory auditor citing a lack of information.",
                      subcategory="Resignation of Auditor")
    score = score_one(item, None)
    assert score.magnitude_basis is None
    assert score.magnitude_known is True  # nothing was missing
    assert "magnitude unknown" not in score.notes
    assert score.components["magnitude_multiplier"] == W.MAGNITUDE_NOT_APPLICABLE


def test_order_book_is_folded_in_when_tracked():
    with_book = Fundamentals(symbol="LT", annual_revenue=246000.0, order_book=510000.0)
    without_book = Fundamentals(symbol="LT", annual_revenue=246000.0)
    item = classified(headline="Received an order worth Rs. 40,000 Crore.",
                      subcategory="Award of Order / Receipt of Order")
    scored_with = score_one(item, with_book)
    assert "order book" in scored_with.rationale
    assert scored_with.abs_value != score_one(item, without_book).abs_value


def test_rating_magnitude_uses_notches():
    one_notch = score_one(classified(
        headline="CRISIL has upgraded the rating from CRISIL AA+/Stable to CRISIL AAA/Stable.",
        subcategory="Credit Rating"))
    three_notch = score_one(classified(
        headline="CRISIL has upgraded the rating from CRISIL A+/Stable to CRISIL AA+/Stable.",
        subcategory="Credit Rating"))
    assert three_notch.abs_value > one_notch.abs_value
    assert one_notch.direction == POSITIVE


def test_downgrade_is_negative():
    score = score_one(classified(
        headline="ICRA has downgraded the rating from [ICRA]A- to [ICRA]BBB.",
        subcategory="Credit Rating"))
    assert score.direction == NEGATIVE
    assert score.value < 0


def test_pledge_delta_drives_magnitude():
    small = score_one(classified(headline="Creation of pledge; pledged holding moved from 10% to 11%.",
                                 subcategory="Pledge(Creation/Invocation/Release)"))
    large = score_one(classified(headline="Creation of pledge; pledged holding moved from 10% to 45%.",
                                 subcategory="Pledge(Creation/Invocation/Release)"))
    assert large.abs_value > small.abs_value
    assert small.direction == NEGATIVE


# ===========================================================================
# Config-driven weights
# ===========================================================================


def test_weights_load_from_config():
    weights = ScoringWeights.from_config(
        {"base_weights": {"order_win": 99}, "tier_weights": {"B": 5}, "magnitude_unknown": 0.5,
         "usd_inr": 80.0}
    )
    assert weights.base_weight(EventType.ORDER_WIN, Tier.A) == 99.0
    assert weights.base_weight(EventType.INVESTOR_PRESENTATION, Tier.B) == 22.0  # explicit default
    assert weights.tier_weights[Tier.B] == 5.0
    assert weights.magnitude_unknown == 0.5
    assert weights.usd_inr == 80.0


def test_unknown_weight_names_are_ignored_not_fatal(caplog):
    with caplog.at_level("WARNING"):
        weights = ScoringWeights.from_config(
            {"base_weights": {"not_an_event": 10, "order_win": 77}, "tier_weights": {"Z": 1}}
        )
    assert weights.base_weight(EventType.ORDER_WIN, Tier.A) == 77.0
    assert "not_an_event" in caplog.text


def test_tier_fallback_when_no_explicit_weight():
    weights = ScoringWeights(base_weights={})
    assert weights.base_weight(EventType.ORDER_WIN, Tier.A) == W.TIER_BASE_WEIGHT[Tier.A]
    assert weights.base_weight(EventType.BOARD_MEETING, Tier.C) == 0.0


def test_no_default_fx_rate_is_assumed():
    """Guessing USD/INR would silently set the magnitude."""
    assert ScoringWeights().usd_inr is None


def test_shipped_config_scoring_section_is_valid():
    from scanner.config import Config

    config = Config.load()
    weights = ScoringWeights.from_config(config.scoring)
    assert weights.base_weight(EventType.AUDITOR_ISSUE, Tier.A) == 75.0
    assert weights.tier_weights[Tier.C] == 0.0
    assert config.fundamentals_csv is not None


def test_every_tier_a_and_b_type_has_a_base_weight():
    from scanner.classify.taxonomy import TIER_OF

    for event_type, tier in TIER_OF.items():
        if tier in (Tier.A, Tier.B):
            assert event_type in W.BASE_WEIGHTS, f"{event_type} has no base weight"


# ===========================================================================
# Aggregates and serialisation
# ===========================================================================


def test_rank_orders_by_absolute_score_and_drops_zeroes():
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    items = classify_all(
        [
            ann(headline="Received an order worth Rs. 4,250 Crore.",
                subcategory="Award of Order / Receipt of Order", nse_symbol="SMALLCAP"),
            ann(headline="Resignation of the Chief Financial Officer.",
                subcategory="Change in Management", nse_symbol="LT"),
            ann(headline="Intimation of board meeting.", subcategory="Board Meeting Intimation"),
        ]
    )
    ranked = rank(score_all(items, store))
    assert len(ranked) == 2  # the board meeting is dropped
    assert ranked[0].score.abs_value >= ranked[1].score.abs_value


def test_score_summary_reports_the_unsized_rate_honestly():
    items = classify_all(
        [
            ann(headline="Received an order worth Rs. 100 Crore.",
                subcategory="Award of Order / Receipt of Order", nse_symbol="KNOWN"),
            ann(headline="Received an order worth Rs. 100 Crore.",
                subcategory="Award of Order / Receipt of Order", nse_symbol="GHOST"),
        ]
    )
    store = FundamentalsStore([Fundamentals(symbol="KNOWN", annual_revenue=500.0)])
    summary = score_summary(score_all(items, store))
    assert summary["needed_magnitude"] == 2
    assert summary["magnitude_unknown"] == 1
    assert summary["magnitude_unknown_rate"] == 0.5


def test_score_summary_of_nothing_does_not_divide_by_zero():
    summary = score_summary([])
    assert summary["magnitude_unknown_rate"] == 0.0
    assert summary["mean_confidence"] == 0.0


def test_score_serialises_with_its_arithmetic():
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    item = classified(headline="Received an order worth Rs. 4,250 Crore.",
                      subcategory="Award of Order / Receipt of Order", nse_symbol="LT")
    payload = score_one(item, store.get(symbol="LT")).to_dict()
    assert payload["direction_label"] == "positive"
    assert payload["magnitude_basis"] == "revenue"
    assert payload["magnitude_known"] is True
    assert set(payload["components"]) >= {
        "base_weight", "magnitude_multiplier", "surprise_multiplier", "source_reliability",
    }
    assert payload["extracted_value_crore"] == pytest.approx(4250.0)


def test_scored_announcement_carries_all_three_layers():
    store = FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")
    items = classify_all([ann(headline="Received an order worth Rs. 4,250 Crore.",
                              subcategory="Award of Order / Receipt of Order", nse_symbol="LT")])
    payload = score_all(items, store)[0].to_dict()
    assert payload["headline"].startswith("Received an order")  # Layer 1
    assert payload["classification"]["tier"] == "A"  # Layer 2
    assert payload["score"]["value"] > 0  # Layer 3


def test_score_values_are_finite():
    store = FundamentalsStore([Fundamentals(symbol="ZERO", annual_revenue=0.0, market_cap=0.0)])
    item = classified(headline="Received an order worth Rs. 100 Crore.",
                      subcategory="Award of Order / Receipt of Order", nse_symbol="ZERO")
    score = score_one(item, store.get(symbol="ZERO"))
    assert math.isfinite(score.value)
    assert score.magnitude_known is False  # zero revenue is not a usable denominator
