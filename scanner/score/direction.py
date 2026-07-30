"""Direction: does this event read positive, negative, or ambiguous?

+1 / -1 / 0. Several event types have no inherent sign and must be read from the
text -- a pledge disclosure is bad news on creation and good news on release, and
the same category code covers both.

Ambiguous (0) is a real answer, not a failure. A fundraise is dilution *and*
growth capital; results are good or bad depending on numbers this layer may not
have. Forcing a sign onto those would fabricate conviction, so they score 0 and
the report shows them as directionally unresolved.
"""

from __future__ import annotations

import re

from ..classify.taxonomy import EventType

AMBIGUOUS = 0
POSITIVE = 1
NEGATIVE = -1

#: Event types whose sign is inherent, needing no text.
INHERENT_DIRECTION: dict[EventType, int] = {
    EventType.ORDER_WIN: POSITIVE,
    EventType.ORDER_LOSS: NEGATIVE,
    EventType.DEMERGER_SPINOFF: POSITIVE,  # value unlock is the usual read
    EventType.CAPEX_EXPANSION: POSITIVE,
    EventType.AUDITOR_ISSUE: NEGATIVE,
    EventType.REGULATORY_LEGAL: NEGATIVE,
    EventType.DEBT_REPAYMENT_REFINANCE: POSITIVE,
    # Deliberately unsigned:
    #   RESULTS, GUIDANCE_CHANGE  -> depends on the numbers
    #   FUNDRAISE                 -> dilution vs growth capital
    #   MA_ACQUISITION/DIVESTMENT -> depends on price and asset quality
    #   JV_PARTNERSHIP_MOU        -> usually non-binding
    #   INVESTOR_PRESENTATION, RELATED_PARTY_TRANSACTION
    #   BLOCK_BULK_DEAL           -> a buyer and a seller, both disclosed
}

_POSITIVE_CUES: dict[EventType, tuple[str, ...]] = {
    EventType.RATING_ACTION: ("upgrad", "revised upwards", "outlook revised to positive", "outlook: positive"),
    EventType.PLEDGE_CHANGE: ("release", "revocation", "revoke", "de-pledg", "depledg", "satisfaction of"),
    EventType.PROMOTER_STAKE_CHANGE: ("acquisition of shares", "purchase", "acquired", "increase in promoter",
                                      "subscribed"),
    EventType.MANAGEMENT_CHANGE: ("appointment", "appointed", "elevated", "re-appointment", "reappoint"),
    EventType.PLANT_DISRUPTION: ("resum", "restart", "recommenc", "back to normal", "resolved"),
    EventType.DIVIDEND_BUYBACK: ("dividend", "buyback", "buy-back", "buy back", "bonus issue"),
    EventType.RESULTS: ("highest ever", "record revenue", "record profit", "margin expansion",
                        "ahead of estimates", "turnaround", "returned to profit"),
    EventType.GUIDANCE_CHANGE: ("raised", "upgraded the guidance", "revised upwards", "increased its target"),
    EventType.MA_DIVESTMENT: ("debt reduction", "deleverag", "unlock", "monetis", "monetiz"),
}

_NEGATIVE_CUES: dict[EventType, tuple[str, ...]] = {
    EventType.RATING_ACTION: ("downgrad", "revised downwards", "outlook revised to negative",
                              "rating watch with negative", "credit watch with negative", "default"),
    EventType.PLEDGE_CHANGE: ("creation of pledge", "created a pledge", "pledge creation", "invocation",
                              "invoked", "encumbrance created", "additional pledge"),
    EventType.PROMOTER_STAKE_CHANGE: ("sale of shares", "sold", "disposal", "offloaded",
                                      "decrease in promoter", "reduction in promoter"),
    EventType.MANAGEMENT_CHANGE: ("resignation", "resigned", "cessation", "stepping down", "steps down",
                                  "demise", "terminated", "removal"),
    EventType.PLANT_DISRUPTION: ("shutdown", "shut down", "suspension", "force majeure", "lockout",
                                 "lock-out", "strike", "fire at", "halted", "closure"),
    EventType.RESULTS: ("loss for the", "net loss", "margin contraction", "decline in revenue",
                        "below estimates", "shortfall", "impairment"),
    EventType.GUIDANCE_CHANGE: ("lowered", "cut its", "withdraw", "revised downwards", "reduced its target"),
    EventType.DIVIDEND_BUYBACK: ("not recommend", "no dividend", "omitted the dividend", "passed the dividend"),
}


def _first_cue(text: str, cues: tuple[str, ...]) -> str | None:
    for cue in cues:
        if cue in text:
            return cue
    return None


def infer_direction(event_type: EventType, text: str) -> tuple[int, str | None]:
    """Return ``(direction, evidence)`` for an event.

    Text is expected already lowercased. When both a positive and a negative cue
    are present the result is :data:`AMBIGUOUS` -- a filing that reads both ways
    should not be handed a confident sign.
    """
    lowered = (text or "").lower()

    positive_cue = _first_cue(lowered, _POSITIVE_CUES.get(event_type, ()))
    negative_cue = _first_cue(lowered, _NEGATIVE_CUES.get(event_type, ()))

    if positive_cue and negative_cue:
        return AMBIGUOUS, f"conflicting cues: {positive_cue!r} and {negative_cue!r}"
    if negative_cue:
        return NEGATIVE, negative_cue
    if positive_cue:
        return POSITIVE, positive_cue

    if event_type in INHERENT_DIRECTION:
        return INHERENT_DIRECTION[event_type], "inherent to event type"
    return AMBIGUOUS, None


def direction_label(direction: int) -> str:
    return {POSITIVE: "positive", NEGATIVE: "negative"}.get(direction, "ambiguous")


_SURPRISE_NEGATION = re.compile(r"\bno\s+(?:material|significant)\b")


def has_surprise_cue(text: str, cues: tuple[str, ...]) -> str | None:
    """First surprise cue present, ignoring "no material change" boilerplate."""
    lowered = (text or "").lower()
    if _SURPRISE_NEGATION.search(lowered):
        return None
    return _first_cue(lowered, cues)
