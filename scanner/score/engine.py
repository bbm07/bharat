"""Layer 3: materiality scoring.

    score = sign(direction) * clamp(base_weight * magnitude * surprise * reliability, 0, 100)

Consumes Layer 2's :class:`~scanner.classify.taxonomy.Classification` and the
company's fundamentals; produces a signed score in [-100, +100], a confidence in
[0, 1], and a rationale that **states the numbers it used**.

Three rules this module enforces:

1. **Tier C and UNKNOWN score zero.** Noise is not ranked, and an unjudged
   filing is not scored as if it had been judged.
2. **Missing fundamentals are reported, not assumed.** When a magnitude basis
   exists but the denominator does not, the multiplier is the explicit
   ``MAGNITUDE_UNKNOWN`` (below 1.0, so an unquantified event ranks below an
   equivalent one we could size) and confidence drops. It never silently
   becomes 1.0.
3. **Every score carries its arithmetic.** :attr:`Score.components` records each
   factor, so a disputed number can be traced rather than re-derived.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from ..classify.engine import ClassifiedAnnouncement
from ..classify.taxonomy import EventType, Tier
from ..models import Announcement
from . import weights as W
from .amounts import largest_amount, parse_percentages, parse_rating_change
from .direction import AMBIGUOUS, direction_label, has_surprise_cue, infer_direction
from .fundamentals import Fundamentals, FundamentalsStore

log = logging.getLogger(__name__)

#: Which denominator each event type is sized against. Types absent from this map
#: have no ratio basis -- their materiality genuinely is not a number (an auditor
#: resignation is severe regardless of company size).
MAGNITUDE_BASIS: dict[EventType, str] = {
    EventType.ORDER_WIN: "revenue",
    EventType.ORDER_LOSS: "revenue",
    EventType.MA_ACQUISITION: "market_cap",
    EventType.MA_DIVESTMENT: "market_cap",
    EventType.CAPEX_EXPANSION: "market_cap",
    EventType.FUNDRAISE: "equity",
    EventType.PLEDGE_CHANGE: "pledge",
    EventType.PROMOTER_STAKE_CHANGE: "promoter_stake",
    EventType.RATING_ACTION: "rating",
    EventType.RELATED_PARTY_TRANSACTION: "revenue",
    EventType.DEBT_REPAYMENT_REFINANCE: "market_cap",
}


@dataclass(slots=True)
class Score:
    """A signed materiality score with its full derivation."""

    value: float  # signed, [-100, +100]
    confidence: float  # [0, 1]
    direction: int  # +1 / -1 / 0
    rationale: str
    #: Every factor in the product, for audit.
    components: dict[str, float | str | None] = field(default_factory=dict)
    #: Which denominator was used ("revenue", "market_cap", ...) or None.
    magnitude_basis: str | None = None
    #: False when a basis applied but the fundamentals were absent.
    magnitude_known: bool = True
    #: The figure extracted from the text, in INR crore.
    extracted_value_crore: float | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def abs_value(self) -> float:
        return abs(self.value)

    @property
    def is_ranked(self) -> bool:
        """Whether this belongs in the ranked feed at all."""
        return self.value != 0.0 or self.direction != AMBIGUOUS

    def to_dict(self) -> dict[str, object]:
        return {
            "value": round(self.value, 2),
            "abs_value": round(self.abs_value, 2),
            "confidence": round(self.confidence, 3),
            "direction": self.direction,
            "direction_label": direction_label(self.direction),
            "rationale": self.rationale,
            "magnitude_basis": self.magnitude_basis,
            "magnitude_known": self.magnitude_known,
            "extracted_value_crore": self.extracted_value_crore,
            "components": dict(self.components),
            "notes": list(self.notes),
        }


@dataclass(slots=True)
class ScoredAnnouncement:
    announcement: Announcement
    classification: object  # Classification; kept loose to avoid a circular import
    score: Score

    def to_dict(self, include_raw: bool = False) -> dict[str, object]:
        return {
            **self.announcement.to_dict(include_raw=include_raw),
            "classification": self.classification.to_dict(),  # type: ignore[attr-defined]
            "score": self.score.to_dict(),
        }


def _zero_score(reason: str, direction: int = AMBIGUOUS) -> Score:
    return Score(
        value=0.0,
        confidence=1.0,  # we are confident it should not be ranked
        direction=direction,
        rationale=reason,
        components={"base_weight": 0.0},
        magnitude_basis=None,
    )


# ---------------------------------------------------------------------------
# Magnitude
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Magnitude:
    multiplier: float
    known: bool
    basis: str | None
    detail: str
    extracted_crore: float | None = None


def _magnitude_from_ratio(
    value_crore: float | None,
    denominator: float | None,
    curve: W.Curve,
    basis: str,
    denominator_label: str,
    unknown_multiplier: float,
) -> _Magnitude:
    if value_crore is None:
        return _Magnitude(unknown_multiplier, False, basis, f"no value found in the text to size against {denominator_label}")
    if not denominator:
        return _Magnitude(
            unknown_multiplier, False, basis,
            f"₹{value_crore:,.0f} cr found but {denominator_label} unknown, so the ratio could not be computed",
            value_crore,
        )
    ratio = value_crore / denominator
    return _Magnitude(
        W.apply_curve(ratio, curve), True, basis,
        f"₹{value_crore:,.0f} cr = {ratio:.1%} of {denominator_label}",
        value_crore,
    )


def _compute_magnitude(
    event_type: EventType,
    text: str,
    fundamentals: Fundamentals | None,
    weights: W.ScoringWeights,
) -> _Magnitude:
    basis = MAGNITUDE_BASIS.get(event_type)
    if basis is None:
        return _Magnitude(W.MAGNITUDE_NOT_APPLICABLE, True, None, "materiality of this event kind is not a ratio")

    unknown = weights.magnitude_unknown

    if basis == "rating":
        change = parse_rating_change(text)
        if change is None:
            return _Magnitude(unknown, False, basis, "no rating transition found (reaffirmation or new rating)")
        detail = f"{change.from_grade} -> {change.to_grade}, {abs(change.notches)} notch(es)"
        if change.crosses_investment_grade:
            detail += ", crosses the investment-grade boundary"
        return _Magnitude(
            W.notch_multiplier(change.notches, change.crosses_investment_grade), True, basis, detail
        )

    if basis in {"pledge", "promoter_stake"}:
        percentages = parse_percentages(text)
        if not percentages:
            return _Magnitude(unknown, False, basis, "no percentage found in the text")
        # Filings state before and after; the delta is what matters. With a single
        # figure, treat it as the change itself.
        delta = abs(percentages[0] - percentages[1]) if len(percentages) >= 2 else percentages[0]
        curve = W.CURVE_PLEDGE if basis == "pledge" else W.CURVE_PROMOTER_STAKE
        return _Magnitude(W.apply_curve(delta, curve), True, basis, f"{delta:.2f} percentage-point change")

    amount = largest_amount(text, usd_inr=weights.usd_inr)
    value_crore = amount.value_crore if amount else None

    if value_crore is None and amount is None:
        # Distinguish "no number at all" from "a number we refused to convert".
        from .amounts import parse_amounts

        foreign = [a for a in parse_amounts(text) if not a.is_usable]
        if foreign:
            return _Magnitude(
                unknown, False, basis,
                f"amount is in {foreign[0].currency} ({foreign[0].raw}) and no FX rate is configured, "
                f"so it was not converted rather than guessed",
            )

    if fundamentals is None:
        return _Magnitude(
            unknown, False, basis,
            "no fundamentals on file for this company, so the magnitude could not be sized"
            + (f" (₹{value_crore:,.0f} cr found in the text)" if value_crore else ""),
            value_crore,
        )

    if basis == "equity":
        # Dilution: prefer an explicit percentage, else value / market cap.
        percentages = parse_percentages(text)
        if percentages:
            dilution = max(percentages)
            return _Magnitude(
                W.apply_curve(dilution, W.CURVE_DILUTION), True, basis,
                f"{dilution:.1f}% dilution", value_crore,
            )
        # No explicit dilution percentage: raise amount / market cap is a decent
        # proxy for it, since a fresh issue at roughly market price dilutes by
        # about that fraction.
        return _magnitude_from_ratio(
            value_crore, fundamentals.market_cap, W.CURVE_MARKET_CAP, basis, "market cap", unknown
        )

    if basis == "revenue":
        primary = _magnitude_from_ratio(
            value_crore, fundamentals.annual_revenue, W.CURVE_REVENUE, basis, "annual revenue", unknown
        )
        # Where an order book is tracked, fold it in -- an order that is large
        # against revenue but small against the book is less of a shift.
        if primary.known and fundamentals.order_book and value_crore:
            ob_ratio = value_crore / fundamentals.order_book
            ob_multiplier = W.apply_curve(ob_ratio, W.CURVE_ORDER_BOOK)
            blended = (primary.multiplier + ob_multiplier) / 2
            primary.multiplier = blended
            primary.detail += f"; {ob_ratio:.1%} of the ₹{fundamentals.order_book:,.0f} cr order book"
        return primary

    return _magnitude_from_ratio(
        value_crore, fundamentals.market_cap, W.CURVE_MARKET_CAP, basis, "market cap", unknown
    )


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score_one(
    item: ClassifiedAnnouncement,
    fundamentals: Fundamentals | None = None,
    weights: W.ScoringWeights | None = None,
) -> Score:
    """Score a single classified announcement."""
    weights = weights or W.ScoringWeights()
    cls = item.classification
    ann = item.announcement

    if cls.tier is Tier.C:
        return _zero_score(f"Not scored — {cls.rationale}")
    if cls.tier is Tier.UNKNOWN:
        return _zero_score(
            "Not scored — unrecognised disclosure, flagged for review rather than ranked"
        )

    text = f"{ann.headline} {ann.body}"
    lowered = text.lower()

    direction, direction_evidence = infer_direction(cls.event_type, lowered)
    magnitude = _compute_magnitude(cls.event_type, text, fundamentals, weights)

    surprise_cue = has_surprise_cue(lowered, W.SURPRISE_CUES)
    surprise = W.SURPRISE_ELEVATED if surprise_cue else W.SURPRISE_NEUTRAL

    base = weights.base_weight(cls.event_type, cls.tier)
    reliability = ann.source_reliability

    raw = base * magnitude.multiplier * surprise * reliability
    unsigned = min(max(raw, 0.0), 100.0)

    # An ambiguous direction keeps its magnitude -- the event is still material,
    # we just cannot say which way. Layer 5 shows these separately rather than
    # ranking them as if they were positive.
    value = unsigned * (direction if direction != AMBIGUOUS else 0)
    if direction == AMBIGUOUS:
        value = 0.0

    # Confidence starts from Layer 2's own confidence and is reduced for each
    # thing we had to guess at.
    confidence = float(cls.confidence)
    notes: list[str] = []
    if not magnitude.known:
        confidence *= 0.6
        notes.append("magnitude unknown")
    if direction == AMBIGUOUS:
        confidence *= 0.7
        notes.append("direction unresolved")
    if cls.needs_review:
        confidence *= 0.85
        notes.append("classification flagged for review")
    confidence = round(min(max(confidence, 0.0), 1.0), 3)

    parts = [f"{direction_label(direction)}", magnitude.detail]
    if surprise_cue:
        parts.append(f"surprise cue {surprise_cue!r}")
    if unsigned >= 100.0 and raw > 100.0:
        parts.append("clamped at 100")
    rationale = f"{cls.rationale} — {'; '.join(p for p in parts if p)}"

    return Score(
        value=round(value, 2),
        confidence=confidence,
        direction=direction,
        rationale=rationale,
        components={
            "base_weight": base,
            "magnitude_multiplier": round(magnitude.multiplier, 3),
            "surprise_multiplier": surprise,
            "source_reliability": reliability,
            "unsigned_before_clamp": round(raw, 2),
            "direction_evidence": direction_evidence,
        },
        magnitude_basis=magnitude.basis,
        magnitude_known=magnitude.known,
        extracted_value_crore=magnitude.extracted_crore,
        notes=notes,
    )


def score_all(
    items: Iterable[ClassifiedAnnouncement],
    store: FundamentalsStore | None = None,
    weights: W.ScoringWeights | None = None,
) -> list[ScoredAnnouncement]:
    """Score every classified announcement, newest-first order preserved."""
    weights = weights or W.ScoringWeights()
    out: list[ScoredAnnouncement] = []
    for item in items:
        fundamentals = store.for_announcement(item.announcement) if store else None
        out.append(
            ScoredAnnouncement(
                announcement=item.announcement,
                classification=item.classification,
                score=score_one(item, fundamentals, weights),
            )
        )
    return out


def rank(scored: Sequence[ScoredAnnouncement]) -> list[ScoredAnnouncement]:
    """Rank by |score| descending, dropping unranked (Tier C / unknown) rows."""
    ranked = [s for s in scored if s.score.abs_value > 0]
    return sorted(ranked, key=lambda s: (s.score.abs_value, s.score.confidence), reverse=True)


def score_summary(scored: Sequence[ScoredAnnouncement]) -> dict[str, object]:
    """Aggregate view, including how much of the day we could actually size.

    ``magnitude_unknown_rate`` is the honest headline: a day where most events
    could not be sized is a day this layer has little to say about, and that is
    reported rather than hidden behind plausible-looking numbers.
    """
    scorable = [s for s in scored if s.score.abs_value > 0 or s.score.direction != AMBIGUOUS]
    needed_magnitude = [s for s in scored if s.score.magnitude_basis is not None]
    unsized = [s for s in needed_magnitude if not s.score.magnitude_known]
    return {
        "total": len(scored),
        "ranked": len([s for s in scored if s.score.abs_value > 0]),
        "zero_scored": len([s for s in scored if s.score.abs_value == 0]),
        "positive": len([s for s in scored if s.score.value > 0]),
        "negative": len([s for s in scored if s.score.value < 0]),
        "direction_unresolved": len([s for s in scorable if s.score.direction == AMBIGUOUS]),
        "needed_magnitude": len(needed_magnitude),
        "magnitude_unknown": len(unsized),
        "magnitude_unknown_rate": (
            round(len(unsized) / len(needed_magnitude), 3) if needed_magnitude else 0.0
        ),
        "mean_confidence": (
            round(sum(s.score.confidence for s in scorable) / len(scorable), 3) if scorable else 0.0
        ),
    }
