from __future__ import annotations

from datetime import datetime

import pytest

from scanner.classify import EventType, Tier, classify, classify_all, coverage_summary, tier_counts
from scanner.classify.rules import detect_internal_reorg, match_category, match_keywords, normalise
from scanner.classify.taxonomy import RATIONALE, TIER_OF
from scanner.models import IST, Announcement


def ann(headline="", body="", category="", subcategory="", **kw) -> Announcement:
    base = dict(
        source="BSE",
        source_id="t-1",
        source_reliability=1.0,
        company_name="Test Ltd",
        disclosed_at=datetime(2026, 7, 29, 15, 0, tzinfo=IST),
    )
    base.update(kw)
    return Announcement(headline=headline, body=body, category=category, subcategory=subcategory, **base)


# ===========================================================================
# The calibration case — the acceptance test for this layer
# ===========================================================================

NTPC_HEADLINE = (
    "NTPC Ltd has informed the Exchange that the Board has granted in-principle approval for the "
    "merger of its two wholly-owned step-down subsidiaries in the United States, namely NTPC USA "
    "Holdings Inc. and NTPC Power America Inc., into NTPC International Ltd, the Company's material "
    "wholly-owned subsidiary. There is no change in the shareholding pattern of the Company and no "
    "impact on consolidated financials."
)
NTPC_BODY = (
    "The proposed merger is an internal reorganisation undertaken for administrative and cost "
    "efficiency. The entities being merged are wholly-owned and remain within the consolidation boundary."
)


def test_calibration_case_lands_in_tier_c():
    """The whole point of Layer 2: this must not be flagged as material."""
    result = classify(ann(headline=NTPC_HEADLINE, body=NTPC_BODY,
                          category="Corp. Action", subcategory="Scheme of Arrangement"))
    assert result.tier is Tier.C
    assert result.event_type is EventType.INTERNAL_REORG_WOS
    assert result.is_wholly_owned_internal_reorg is True
    assert result.is_value_event is False


def test_calibration_case_beats_the_tier_a_category_code():
    """"Scheme of Arrangement" alone would map to a Tier A demerger.

    The suppressor has to override the exchange code, not defer to it -- that
    override is the only thing standing between us and a false positive here.
    """
    without_text = classify(ann(headline="Scheme of arrangement approved by the Board",
                                category="Corp. Action", subcategory="Scheme of Arrangement"))
    assert without_text.tier is Tier.A  # the code's own verdict

    with_text = classify(ann(headline=NTPC_HEADLINE, body=NTPC_BODY,
                             category="Corp. Action", subcategory="Scheme of Arrangement"))
    assert with_text.tier is Tier.C
    assert "reorg:wholly_owned_internal" in with_text.matched_rules


def test_calibration_case_rationale_explains_why_it_is_noise():
    """The brief requires a reason, not a bare label."""
    result = classify(ann(headline=NTPC_HEADLINE, body=NTPC_BODY,
                          category="Corp. Action", subcategory="Scheme of Arrangement"))
    reason = result.rationale.lower()
    assert "no economic interest changes hands" in reason
    assert "consolidation boundary" in reason


def test_calibration_case_is_high_confidence_when_corroborated():
    corroborated = classify(ann(headline=NTPC_HEADLINE, body=NTPC_BODY,
                                subcategory="Scheme of Arrangement"))
    assert corroborated.confidence >= 0.95
    assert corroborated.needs_review is False

    # Same structure, but nothing confirming that no interest moves.
    bare = classify(ann(headline="Approval for merger of two wholly-owned subsidiaries of the Company",
                        subcategory="Scheme of Arrangement"))
    assert bare.event_type is EventType.INTERNAL_REORG_WOS
    assert bare.confidence < corroborated.confidence
    assert bare.needs_review is True  # lower conviction gets a second look


def test_calibration_case_evidence_is_auditable():
    result = classify(ann(headline=NTPC_HEADLINE, body=NTPC_BODY, subcategory="Scheme of Arrangement"))
    # Evidence is captured from the normalised text, where punctuation is
    # stripped -- "wholly-owned" is recorded as "wholly owned".
    joined = " ".join(result.evidence).lower()
    assert "merger" in joined
    assert "wholly owned" in joined or "step down subsidiar" in joined


@pytest.mark.parametrize(
    "text",
    [
        "merger of its wholly owned subsidiary into the Company",
        "amalgamation of two wholly-owned subsidiaries with effect from 1 April",
        "scheme of arrangement between the Company and its wholly owned subsidiary",
        "consolidation of its subsidiaries, all of which are 100% owned",
        "internal restructuring involving step-down subsidiaries of the Company",
        "merger of fellow subsidiaries, both wholly owned by the parent",
    ],
)
def test_internal_reorg_phrasing_variants(text):
    assert classify(ann(headline=text)).event_type is EventType.INTERNAL_REORG_WOS


# -- the suppressor must not eat real M&A -----------------------------------


def test_real_acquisition_making_a_target_wholly_owned_is_not_suppressed():
    """The dangerous false negative: a genuine purchase mentions "wholly-owned"."""
    result = classify(
        ann(
            headline=(
                "The Company has executed a share purchase agreement to acquire 100% of the equity "
                "of Alpha Components Pvt Ltd for a consideration of Rs. 1,200 Crore, pursuant to "
                "which Alpha will become a wholly-owned subsidiary of the Company."
            ),
            category="Corp. Action",
            subcategory="Acquisition",
        )
    )
    assert result.is_wholly_owned_internal_reorg is False
    assert result.tier is Tier.A
    assert result.event_type is EventType.MA_ACQUISITION
    # "Acquisition" is a known-ambiguous code (BSE files internal reorgs under it
    # too), so an M&A call always gets a second look.
    assert result.needs_review is True


def test_reorg_and_third_party_signals_together_stay_tier_a_with_a_caveat():
    """Both readings present: surface it as M&A, and say so in the rationale.

    Wrongly suppressing a genuine acquisition costs far more than surfacing one
    extra filing, so ambiguity resolves upward and is stated, not hidden.
    """
    result = classify(
        ann(
            headline=(
                "Scheme of amalgamation involving the Company's wholly-owned subsidiary, pursuant to a "
                "definitive agreement to acquire the balance stake from the selling shareholders for "
                "Rs. 800 Crore."
            ),
            category="Corp. Action",
            subcategory="Scheme of Arrangement",
        )
    )
    assert result.is_wholly_owned_internal_reorg is False
    assert result.tier is Tier.A
    assert result.event_type is EventType.MA_ACQUISITION
    assert result.needs_review is True
    assert "third-party deal is also indicated" in result.rationale
    assert "reorg:contested" in result.matched_rules


def test_contested_case_is_flagged_not_silently_resolved():
    is_reorg, contested, evidence = detect_internal_reorg(
        normalise(
            "Scheme of amalgamation of the wholly-owned subsidiary, following a definitive agreement "
            "to acquire the remaining stake from the selling shareholders"
        )
    )
    assert is_reorg is False
    assert contested is True
    assert evidence  # the conflicting signals are recorded


def test_genuine_demerger_stays_tier_a():
    result = classify(
        ann(
            headline=(
                "The Board approved the demerger of the Company's consumer products division into a "
                "separate listed entity, with shareholders receiving one share for every two held."
            ),
            category="Corp. Action",
            subcategory="Scheme of Arrangement",
        )
    )
    assert result.event_type is EventType.DEMERGER_SPINOFF
    assert result.tier is Tier.A
    assert result.is_wholly_owned_internal_reorg is False


# ===========================================================================
# Tier C suppression of ordinary procedural noise
# ===========================================================================


@pytest.mark.parametrize(
    "category,subcategory,expected",
    [
        ("Board Meeting", "Board Meeting Intimation", EventType.BOARD_MEETING),
        ("Company Update", "Trading Window-XBRL", EventType.TRADING_WINDOW),
        ("Company Update", "Newspaper Publication", EventType.NEWSPAPER_PUBLICATION),
        ("Company Update", "Loss of Share Certificates", EventType.SHARE_CERTIFICATE_RTA),
        ("Corp. Action", "Record Date", EventType.RECORD_DATE_BOOK_CLOSURE),
        ("Corp. Action", "Book Closure", EventType.RECORD_DATE_BOOK_CLOSURE),
        ("AGM/EGM", "AGM", EventType.SHAREHOLDER_MEETING_NOTICE),
        ("AGM/EGM", "Postal Ballot", EventType.SHAREHOLDER_MEETING_NOTICE),
        ("Company Update", "Reconciliation of Share Capital Audit Report", EventType.COMPLIANCE_FILING),
        ("Company Update", "Compliance Certificate", EventType.COMPLIANCE_FILING),
    ],
)
def test_procedural_categories_are_tier_c(category, subcategory, expected):
    result = classify(ann(headline="Please find attached the intimation.", category=category, subcategory=subcategory))
    assert result.event_type is expected
    assert result.tier is Tier.C
    assert result.rationale.lower().startswith("noise:")


def test_trading_window_boilerplate_does_not_become_a_results_event():
    """The false positive an unguarded keyword pass would produce.

    Trading-window notices routinely say "... until 48 hours after declaration of
    financial results". That must not manufacture a Tier A results event.
    """
    result = classify(
        ann(
            headline=(
                "Intimation regarding closure of trading window for dealing in the securities of the "
                "Company from 01 July 2026 till 48 hours after declaration of financial results."
            ),
            category="Company Update",
            subcategory="Trading Window-XBRL",
        )
    )
    assert result.event_type is EventType.TRADING_WINDOW
    assert result.tier is Tier.C


def test_board_meeting_intimation_mentioning_results_stays_noise():
    result = classify(
        ann(
            headline=(
                "Intimation that a meeting of the Board will be held on 05 August 2026 to consider "
                "and approve the unaudited financial results for the quarter ended 30 June 2026."
            ),
            category="Board Meeting",
            subcategory="Board Meeting Intimation",
        )
    )
    assert result.event_type is EventType.BOARD_MEETING
    assert result.tier is Tier.C


def test_board_meeting_outcome_can_be_refined_upward():
    """"Outcome of Board Meeting" is ambiguous, so keywords are allowed in."""
    result = classify(
        ann(
            headline="The Board has recommended a special dividend of Rs. 18 per equity share.",
            category="Board Meeting",
            subcategory="Outcome of Board Meeting",
        )
    )
    assert result.event_type is EventType.DIVIDEND_BUYBACK
    assert result.tier is Tier.A


# ===========================================================================
# Tier A / B classification
# ===========================================================================


@pytest.mark.parametrize(
    "subcategory,expected",
    [
        ("Award of Order / Receipt of Order", EventType.ORDER_WIN),
        ("Financial Results", EventType.RESULTS),
        ("Credit Rating", EventType.RATING_ACTION),
        ("Pledge(Creation/Invocation/Release)", EventType.PLEDGE_CHANGE),
        ("Block Deal", EventType.BLOCK_BULK_DEAL),
        ("Dividend", EventType.DIVIDEND_BUYBACK),
        ("Buyback", EventType.DIVIDEND_BUYBACK),
        ("Fund Raising", EventType.FUNDRAISE),
        ("Rights Issue", EventType.FUNDRAISE),
        ("Change in Directors/ Key Managerial Personnel", EventType.MANAGEMENT_CHANGE),
        ("Resignation of Auditor", EventType.AUDITOR_ISSUE),
        ("Penalty", EventType.REGULATORY_LEGAL),
        ("Insolvency and Bankruptcy", EventType.REGULATORY_LEGAL),
        ("Sale or disposal", EventType.MA_DIVESTMENT),
    ],
)
def test_tier_a_categories(subcategory, expected):
    result = classify(ann(headline="Disclosure under Regulation 30.", subcategory=subcategory))
    assert result.event_type is expected
    assert result.tier is Tier.A
    assert result.confidence >= 0.9


@pytest.mark.parametrize(
    "subcategory,expected",
    [
        ("Investor Presentation", EventType.INVESTOR_PRESENTATION),
        ("Analysts/Institutional Investor Meeting", EventType.INVESTOR_PRESENTATION),
        ("Related Party Transactions", EventType.RELATED_PARTY_TRANSACTION),
        ("Joint Venture", EventType.JV_PARTNERSHIP_MOU),
        ("Plant Shutdown", EventType.PLANT_DISRUPTION),
        ("Redemption of Debentures", EventType.DEBT_REPAYMENT_REFINANCE),
    ],
)
def test_tier_b_categories(subcategory, expected):
    result = classify(ann(headline="Disclosure under Regulation 30.", subcategory=subcategory))
    assert result.event_type is expected
    assert result.tier is Tier.B


def test_order_loss_is_distinguished_from_order_win():
    win = classify(ann(headline="The Company has received an order worth Rs. 900 Crore from NHAI."))
    loss = classify(ann(headline="Intimation regarding cancellation of the order received from NHAI."))
    assert win.event_type is EventType.ORDER_WIN
    assert loss.event_type is EventType.ORDER_LOSS
    assert loss.tier is Tier.A  # a loss is material too, direction is Layer 3's call


def test_keyword_only_classification_when_category_is_useless():
    result = classify(
        ann(
            headline="The Company has bagged a letter of award valued at Rs. 2,300 Crore from Indian Railways.",
            category="Others",
            subcategory="",
        )
    )
    assert result.event_type is EventType.ORDER_WIN
    assert result.confidence == pytest.approx(0.60)
    assert result.matched_rules == ["kw:order_win"]


# ===========================================================================
# Unknowns are flagged, not suppressed
# ===========================================================================


def test_unrecognised_filing_is_unknown_not_noise():
    """Defaulting unknowns to Tier C would hide real events behind the filter."""
    result = classify(ann(headline="Please find enclosed the document.", category="Others", subcategory=""))
    assert result.event_type is EventType.UNKNOWN
    assert result.tier is Tier.UNKNOWN
    assert result.tier is not Tier.C
    assert result.needs_review is True
    assert result.is_value_event is False  # not scored either -- simply unjudged
    assert result.confidence == 0.0


def test_unknown_tier_is_not_suppressed_by_default():
    assert Tier.C.is_suppressed_by_default is True
    assert Tier.UNKNOWN.is_suppressed_by_default is False


# ===========================================================================
# Taxonomy and helper invariants
# ===========================================================================


def test_every_event_type_has_a_tier_and_a_rationale():
    for event_type in EventType:
        assert event_type in TIER_OF, f"{event_type} missing from TIER_OF"
        assert event_type in RATIONALE, f"{event_type} missing a rationale"
        assert RATIONALE[event_type].strip()


def test_tier_c_rationales_say_why_it_is_noise():
    for event_type, tier in TIER_OF.items():
        if tier is Tier.C:
            assert RATIONALE[event_type].lower().startswith("noise:"), event_type


def test_classification_is_serialisable():
    payload = classify(ann(headline=NTPC_HEADLINE, subcategory="Scheme of Arrangement")).to_dict()
    assert payload["tier"] == "C"
    assert payload["event_type"] == "internal_reorg_wos"
    assert payload["is_wholly_owned_internal_reorg"] is True
    assert payload["classifier"] == "rules"
    assert isinstance(payload["confidence"], float)


def test_normalise_does_not_mutate_the_announcement():
    """Exchange codes must stay verbatim for Layer 3 and the report."""
    a = ann(category="Corp. Action", subcategory="Award of Order / Receipt of Order")
    classify(a)
    assert a.category == "Corp. Action"
    assert a.subcategory == "Award of Order / Receipt of Order"


def test_normalise_keeps_rupee_and_percent():
    assert "₹" in normalise("Order worth ₹4,250 crore")
    assert "%" in normalise("Promoter holding fell to 51%")


def test_match_category_returns_none_for_empty_codes():
    assert match_category("", "") is None


def test_match_keywords_returns_none_for_boilerplate():
    assert match_keywords(normalise("Please find attached the document for your records.")) is None


# -- aggregate helpers ------------------------------------------------------


def test_tier_counts_and_coverage_summary():
    items = classify_all(
        [
            ann(headline="Received an order worth Rs. 500 Crore", subcategory="Award of Order / Receipt of Order"),
            ann(headline=NTPC_HEADLINE, body=NTPC_BODY, subcategory="Scheme of Arrangement"),
            ann(headline="Investor presentation attached", subcategory="Investor Presentation"),
            ann(headline="Please find enclosed.", subcategory=""),
        ]
    )
    counts = tier_counts(items)
    assert counts == {"A": 1, "B": 1, "C": 1, "UNKNOWN": 1}

    summary = coverage_summary(items)
    assert summary["total"] == 4
    assert summary["unknown"] == 1
    assert summary["unknown_rate"] == 0.25
    assert summary["value_events"] == 2
    assert summary["suppressed_noise"] == 1
    assert summary["needs_review"] == 1


def test_coverage_summary_of_nothing_does_not_divide_by_zero():
    assert coverage_summary([])["unknown_rate"] == 0.0


def test_classified_announcement_keeps_layer1_record_intact():
    a = ann(headline="Received an order", subcategory="Award of Order / Receipt of Order")
    item = classify_all([a])[0]
    assert item.announcement is a
    payload = item.to_dict(include_raw=False)
    assert payload["headline"] == "Received an order"
    assert payload["classification"]["tier"] == "A"
    assert "raw" not in payload
