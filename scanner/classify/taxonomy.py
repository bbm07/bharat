"""Event taxonomy: the reference table Layer 2 classifies into.

Tier sets the *base* price-materiality of an event kind. It is not the score --
magnitude and surprise are Layer 3's job, and this layer deliberately knows
nothing about them.

    Tier A  high price-materiality (true value events)
    Tier B  conditional -- materiality depends on the content
    Tier C  procedural noise, suppressed by default

One rule about :attr:`Tier.UNKNOWN`: an announcement we could not classify is
**not** noise. Defaulting the unrecognised to Tier C would silently swallow
real events behind a plausible-looking filter, so unknowns get their own tier
and ``needs_review=True``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Tier(str, Enum):
    A = "A"  # high materiality
    B = "B"  # conditional on content
    C = "C"  # procedural noise
    UNKNOWN = "UNKNOWN"  # unrecognised -- review, do not suppress

    @property
    def is_suppressed_by_default(self) -> bool:
        return self is Tier.C


class EventType(str, Enum):
    # -- Tier A: true value events ----------------------------------------
    RESULTS = "results"
    GUIDANCE_CHANGE = "guidance_change"
    ORDER_WIN = "order_win"
    ORDER_LOSS = "order_loss"
    MA_ACQUISITION = "ma_acquisition"
    MA_DIVESTMENT = "ma_divestment"
    DEMERGER_SPINOFF = "demerger_spinoff"
    CAPEX_EXPANSION = "capex_expansion"
    FUNDRAISE = "fundraise"
    PROMOTER_STAKE_CHANGE = "promoter_stake_change"
    PLEDGE_CHANGE = "pledge_change"
    RATING_ACTION = "rating_action"
    DIVIDEND_BUYBACK = "dividend_buyback"
    MANAGEMENT_CHANGE = "management_change"
    AUDITOR_ISSUE = "auditor_issue"
    REGULATORY_LEGAL = "regulatory_legal"
    BLOCK_BULK_DEAL = "block_bulk_deal"

    # -- Tier B: conditional ----------------------------------------------
    INVESTOR_PRESENTATION = "investor_presentation"
    RELATED_PARTY_TRANSACTION = "related_party_transaction"
    JV_PARTNERSHIP_MOU = "jv_partnership_mou"
    PLANT_DISRUPTION = "plant_disruption"
    DEBT_REPAYMENT_REFINANCE = "debt_repayment_refinance"

    # -- Tier C: procedural -----------------------------------------------
    INTERNAL_REORG_WOS = "internal_reorg_wos"  # the calibration case
    BOARD_MEETING = "board_meeting"
    RECORD_DATE_BOOK_CLOSURE = "record_date_book_closure"
    SHAREHOLDER_MEETING_NOTICE = "shareholder_meeting_notice"
    NEWSPAPER_PUBLICATION = "newspaper_publication"
    TRADING_WINDOW = "trading_window"
    SHARE_CERTIFICATE_RTA = "share_certificate_rta"
    COMPLIANCE_FILING = "compliance_filing"

    # -- fallback ----------------------------------------------------------
    UNKNOWN = "unknown"


#: Base tier per event type. Layer 3 reads this to pick a base weight.
TIER_OF: dict[EventType, Tier] = {
    EventType.RESULTS: Tier.A,
    EventType.GUIDANCE_CHANGE: Tier.A,
    EventType.ORDER_WIN: Tier.A,
    EventType.ORDER_LOSS: Tier.A,
    EventType.MA_ACQUISITION: Tier.A,
    EventType.MA_DIVESTMENT: Tier.A,
    EventType.DEMERGER_SPINOFF: Tier.A,
    EventType.CAPEX_EXPANSION: Tier.A,
    EventType.FUNDRAISE: Tier.A,
    EventType.PROMOTER_STAKE_CHANGE: Tier.A,
    EventType.PLEDGE_CHANGE: Tier.A,
    EventType.RATING_ACTION: Tier.A,
    EventType.DIVIDEND_BUYBACK: Tier.A,
    EventType.MANAGEMENT_CHANGE: Tier.A,
    EventType.AUDITOR_ISSUE: Tier.A,
    EventType.REGULATORY_LEGAL: Tier.A,
    EventType.BLOCK_BULK_DEAL: Tier.A,
    EventType.INVESTOR_PRESENTATION: Tier.B,
    EventType.RELATED_PARTY_TRANSACTION: Tier.B,
    EventType.JV_PARTNERSHIP_MOU: Tier.B,
    EventType.PLANT_DISRUPTION: Tier.B,
    EventType.DEBT_REPAYMENT_REFINANCE: Tier.B,
    EventType.INTERNAL_REORG_WOS: Tier.C,
    EventType.BOARD_MEETING: Tier.C,
    EventType.RECORD_DATE_BOOK_CLOSURE: Tier.C,
    EventType.SHAREHOLDER_MEETING_NOTICE: Tier.C,
    EventType.NEWSPAPER_PUBLICATION: Tier.C,
    EventType.TRADING_WINDOW: Tier.C,
    EventType.SHARE_CERTIFICATE_RTA: Tier.C,
    EventType.COMPLIANCE_FILING: Tier.C,
    EventType.UNKNOWN: Tier.UNKNOWN,
}

#: Why this event kind matters, or why it is noise. The brief requires a
#: human-readable reason rather than a bare label, and Layer 3 refines these
#: with the actual magnitude once it has the numbers.
RATIONALE: dict[EventType, str] = {
    EventType.RESULTS: "Periodic results — surprise vs consensus and CFO/EBITDA quality drive the move",
    EventType.GUIDANCE_CHANGE: "Management changed forward guidance — repricing risk on revenue, margin or capex",
    EventType.ORDER_WIN: "Order inflow — materiality depends on value vs order book, revenue and market cap",
    EventType.ORDER_LOSS: "Order cancellation or contract loss — direct hit to order book and revenue visibility",
    EventType.MA_ACQUISITION: "Acquisition of real economic interest — deal value vs market cap drives the move",
    EventType.MA_DIVESTMENT: "Divestment of real economic interest — cash inflow and loss of the asset's earnings",
    EventType.DEMERGER_SPINOFF: "Demerger or spin-off — potential value unlock via separate listing",
    EventType.CAPEX_EXPANSION: "Capacity expansion — future revenue against near-term cash outflow and execution risk",
    EventType.FUNDRAISE: "Fundraising — dilution against the use of proceeds",
    EventType.PROMOTER_STAKE_CHANGE: "Promoter stake change — a direct insider signal on valuation",
    EventType.PLEDGE_CHANGE: "Promoter pledge change — leverage and financial-stress signal",
    EventType.RATING_ACTION: "Credit-rating action — notch delta and any investment-grade crossing repriced debt cost",
    EventType.DIVIDEND_BUYBACK: "Shareholder return — capital-allocation signal, larger if special or unexpected",
    EventType.MANAGEMENT_CHANGE: "Senior management change — continuity and governance risk",
    EventType.AUDITOR_ISSUE: "Auditor resignation or qualified opinion — a first-order accounting red flag",
    EventType.REGULATORY_LEGAL: "Regulatory or legal action — potential penalty, restriction or insolvency risk",
    EventType.BLOCK_BULK_DEAL: "Block or bulk deal — disclosed institutional entry or exit",
    EventType.INVESTOR_PRESENTATION: "Investor material — material only if it carries new numbers or guidance",
    EventType.RELATED_PARTY_TRANSACTION: "Related-party transaction — material if large or unusual against history",
    EventType.JV_PARTNERSHIP_MOU: "JV, partnership or MoU — usually non-binding; discount unless a firm value is attached",
    EventType.PLANT_DISRUPTION: "Plant shutdown, restart or force majeure — production and revenue impact",
    EventType.DEBT_REPAYMENT_REFINANCE: "Debt repayment or refinancing — interest-cost and leverage effect",
    EventType.INTERNAL_REORG_WOS: (
        "Noise: internal reorganisation of wholly-owned entities — no economic interest changes hands, "
        "nothing leaves the consolidation boundary, no impact on consolidated revenue/EBITDA/cash/order book"
    ),
    EventType.BOARD_MEETING: "Noise: board-meeting intimation or routine outcome — procedural",
    EventType.RECORD_DATE_BOOK_CLOSURE: "Noise: record date or book closure — administrative scheduling",
    EventType.SHAREHOLDER_MEETING_NOTICE: "Noise: AGM/EGM notice or voting results — procedural",
    EventType.NEWSPAPER_PUBLICATION: "Noise: newspaper publication of a notice already disclosed",
    EventType.TRADING_WINDOW: "Noise: trading-window closure or reopening — insider-trading compliance",
    EventType.SHARE_CERTIFICATE_RTA: "Noise: duplicate/lost share certificate or RTA change — registry housekeeping",
    EventType.COMPLIANCE_FILING: "Noise: routine compliance certificate or periodic regulatory filing",
    EventType.UNKNOWN: "Unrecognised disclosure — not classified, needs review (deliberately not treated as noise)",
}


@dataclass(slots=True)
class Classification:
    """Layer 2's verdict on one announcement.

    Deliberately carries no score and no direction -- that is Layer 3. Keeping
    "is this a real event?" apart from "how big and which way?" is what stops
    the two collapsing into a single unfalsifiable heuristic.
    """

    event_type: EventType
    tier: Tier
    confidence: float  # [0,1] -- how sure we are of *this* label
    rationale: str
    #: Rule names that fired, in order. The audit trail for a disputed call.
    matched_rules: list[str] = field(default_factory=list)
    #: Substrings that triggered the match, for eyeballing false positives.
    evidence: list[str] = field(default_factory=list)
    #: True when a human (or the LLM pass) should look: unknown or contested.
    needs_review: bool = False
    #: Set when the internal-reorg suppressor fired. Layer 3 must not score it.
    is_wholly_owned_internal_reorg: bool = False
    #: Which pass produced this: "rules" today, "llm" once that lands.
    classifier: str = "rules"

    @property
    def is_value_event(self) -> bool:
        """Tier A/B are candidate value events; C is noise, UNKNOWN is unjudged."""
        return self.tier in (Tier.A, Tier.B)

    def to_dict(self) -> dict[str, object]:
        return {
            "event_type": self.event_type.value,
            "tier": self.tier.value,
            "confidence": round(self.confidence, 3),
            "rationale": self.rationale,
            "matched_rules": list(self.matched_rules),
            "evidence": list(self.evidence),
            "needs_review": self.needs_review,
            "is_wholly_owned_internal_reorg": self.is_wholly_owned_internal_reorg,
            "classifier": self.classifier,
        }
