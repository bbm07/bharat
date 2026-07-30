"""Base weights and magnitude curves for the scoring model.

    score = sign(direction) * clamp(base_weight * magnitude * surprise * reliability, 0, 100)

``base_weight`` is how much an event of this *kind* is worth before anyone looks
at the numbers. ``magnitude`` then scales it by size relative to the company's
own fundamentals, which is the whole reason Layer 3 exists: "order win" is not a
signal, "order win worth 40% of annual revenue" is.

Weights are overridable from ``config/config.yaml`` under ``scoring:`` -- the
brief requires tier weights to live in config, not code. The defaults here are
**engineering judgement, not calibration**. Layer 6 exists to test whether this
ordering corresponds to realised abnormal returns, and it may well say it does
not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from ..classify.taxonomy import EventType, Tier

#: Fallback when an event type has no explicit weight.
TIER_BASE_WEIGHT: dict[Tier, float] = {
    Tier.A: 55.0,
    Tier.B: 28.0,
    Tier.C: 0.0,  # noise scores zero, whatever the numbers say
    Tier.UNKNOWN: 0.0,  # unjudged: no score, and flagged rather than ranked
}

#: Per-type base weights. Differences reflect how reliably the event kind moves a
#: price, not how common it is.
BASE_WEIGHTS: dict[EventType, float] = {
    # Tier A
    EventType.RESULTS: 60.0,
    EventType.GUIDANCE_CHANGE: 62.0,
    EventType.ORDER_WIN: 52.0,
    EventType.ORDER_LOSS: 58.0,  # losses tend to reprice harder than equivalent wins
    EventType.MA_ACQUISITION: 58.0,
    EventType.MA_DIVESTMENT: 55.0,
    EventType.DEMERGER_SPINOFF: 65.0,
    EventType.CAPEX_EXPANSION: 45.0,  # long-dated and execution-dependent
    EventType.FUNDRAISE: 55.0,
    EventType.PROMOTER_STAKE_CHANGE: 60.0,
    EventType.PLEDGE_CHANGE: 58.0,
    EventType.RATING_ACTION: 50.0,
    EventType.DIVIDEND_BUYBACK: 45.0,
    EventType.MANAGEMENT_CHANGE: 48.0,
    EventType.AUDITOR_ISSUE: 75.0,  # the strongest single red flag in the taxonomy
    EventType.REGULATORY_LEGAL: 62.0,
    EventType.BLOCK_BULK_DEAL: 40.0,
    # Tier B
    EventType.INVESTOR_PRESENTATION: 22.0,
    EventType.RELATED_PARTY_TRANSACTION: 30.0,
    EventType.JV_PARTNERSHIP_MOU: 25.0,  # usually non-binding
    EventType.PLANT_DISRUPTION: 35.0,
    EventType.DEBT_REPAYMENT_REFINANCE: 28.0,
}

# ---------------------------------------------------------------------------
# Magnitude curves
# ---------------------------------------------------------------------------

# Each curve is ascending (upper_bound, multiplier). The first bucket whose
# bound the ratio falls under wins. A ratio of None never reaches these -- the
# engine reports the magnitude as unknown instead of picking a bucket.
Curve = Sequence[tuple[float, float]]

INF = float("inf")

#: value / annual revenue. A contract worth 2% of revenue is real but small;
#: one worth half of revenue re-rates the company.
CURVE_REVENUE: Curve = ((0.01, 0.25), (0.05, 0.55), (0.15, 1.0), (0.35, 1.45), (0.75, 1.8), (INF, 2.0))

#: value / market cap. Used for deals and capex, where the cash cost matters
#: more than the revenue it might one day produce.
CURVE_MARKET_CAP: Curve = ((0.01, 0.3), (0.05, 0.65), (0.15, 1.1), (0.30, 1.5), (0.60, 1.85), (INF, 2.0))

#: dilution as a percent of equity.
CURVE_DILUTION: Curve = ((1.0, 0.3), (5.0, 0.7), (10.0, 1.1), (20.0, 1.5), (INF, 1.9))

#: change in pledged percent of promoter holding.
CURVE_PLEDGE: Curve = ((2.0, 0.4), (5.0, 0.8), (15.0, 1.3), (30.0, 1.6), (INF, 1.9))

#: change in promoter holding, in percentage points.
CURVE_PROMOTER_STAKE: Curve = ((0.5, 0.4), (2.0, 0.8), (5.0, 1.2), (10.0, 1.6), (INF, 1.9))

#: order value / order book, where an order book is tracked.
CURVE_ORDER_BOOK: Curve = ((0.02, 0.4), (0.08, 0.8), (0.20, 1.2), (0.40, 1.6), (INF, 1.9))

#: Rating notches. A single notch inside a band is minor; a multi-notch move or
#: an investment-grade crossing is not.
NOTCH_MULTIPLIER: dict[int, float] = {0: 0.4, 1: 0.9, 2: 1.3, 3: 1.6}
NOTCH_MULTIPLIER_MAX = 1.9
#: Applied on top when the action crosses the investment-grade boundary.
INVESTMENT_GRADE_CROSSING_BONUS = 1.35

#: Used when an event type has no magnitude basis at all (management change,
#: auditor resignation). Not a fallback for *missing data* -- those are reported
#: as unknown. This is for events whose materiality genuinely is not a ratio.
MAGNITUDE_NOT_APPLICABLE = 1.0

#: Used when a magnitude basis exists but the fundamentals to compute it do not.
#: Deliberately below 1.0: an unquantified event should rank *below* an equivalent
#: one we could actually size, never above it.
MAGNITUDE_UNKNOWN = 0.7


def apply_curve(ratio: float, curve: Curve) -> float:
    """Map a ratio onto its multiplier bucket."""
    for upper, multiplier in curve:
        if ratio < upper:
            return multiplier
    return curve[-1][1]


def notch_multiplier(notches: int, crosses_investment_grade: bool = False) -> float:
    base = NOTCH_MULTIPLIER.get(abs(notches), NOTCH_MULTIPLIER_MAX)
    if crosses_investment_grade:
        base *= INVESTMENT_GRADE_CROSSING_BONUS
    return base


# ---------------------------------------------------------------------------
# Surprise
# ---------------------------------------------------------------------------

#: Multiplier when the filing contradicts prior guidance or reads as unexpected.
SURPRISE_NEUTRAL = 1.0
SURPRISE_ELEVATED = 1.2
SURPRISE_HIGH = 1.35

#: Phrases that mark an event as unexpected or a break from prior guidance.
SURPRISE_CUES: tuple[str, ...] = (
    "contrary to",
    "revised guidance",
    "lower than previously",
    "higher than previously",
    "withdraw",
    "unexpected",
    "with immediate effect",
    "highest ever",
    "first time",
    "special dividend",
    "one time",
    "exceptional item",
    "ahead of estimates",
    "below estimates",
    "miss",
    "shortfall",
)


@dataclass(slots=True)
class ScoringWeights:
    """Config-driven weights. Anything absent falls back to the defaults above."""

    base_weights: dict[EventType, float] = field(default_factory=lambda: dict(BASE_WEIGHTS))
    tier_weights: dict[Tier, float] = field(default_factory=lambda: dict(TIER_BASE_WEIGHT))
    magnitude_unknown: float = MAGNITUDE_UNKNOWN
    usd_inr: float | None = None  # no default: guessing FX invents the magnitude

    def base_weight(self, event_type: EventType, tier: Tier) -> float:
        if event_type in self.base_weights:
            return self.base_weights[event_type]
        return self.tier_weights.get(tier, 0.0)

    @classmethod
    def from_config(cls, scoring: dict[str, Any] | None) -> "ScoringWeights":
        """Build from the ``scoring:`` section of config.yaml.

        Unknown event-type or tier names are ignored with the rest of the
        section still applied, so a typo degrades one weight instead of
        silently reverting every weight to its default.
        """
        weights = cls()
        if not scoring:
            return weights

        for raw_name, value in (scoring.get("base_weights") or {}).items():
            try:
                weights.base_weights[EventType(str(raw_name))] = float(value)
            except (ValueError, TypeError):
                import logging

                logging.getLogger(__name__).warning(
                    "Ignoring unknown scoring.base_weights entry %r", raw_name
                )

        for raw_name, value in (scoring.get("tier_weights") or {}).items():
            try:
                weights.tier_weights[Tier(str(raw_name).upper())] = float(value)
            except (ValueError, TypeError):
                import logging

                logging.getLogger(__name__).warning(
                    "Ignoring unknown scoring.tier_weights entry %r", raw_name
                )

        if (unknown := scoring.get("magnitude_unknown")) is not None:
            weights.magnitude_unknown = float(unknown)
        if (rate := scoring.get("usd_inr")) is not None:
            weights.usd_inr = float(rate)
        return weights
