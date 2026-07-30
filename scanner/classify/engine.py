"""Layer 2 entry point: turn an :class:`Announcement` into a :class:`Classification`.

Rules-only. The optional LLM second pass is a later step and will slot in behind
a config flag as an alternative ``classifier`` value on the result -- this module
stays runnable offline.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterable, Sequence

from ..models import Announcement
from .rules import (
    AMBIGUOUS_RULES,
    CONFIDENCE_CATEGORY,
    CONFIDENCE_CONTESTED,
    CONFIDENCE_KEYWORD,
    CONFIDENCE_REORG,
    CONFIDENCE_REORG_CORROBORATED,
    CONFIDENCE_UNKNOWN,
    detect_internal_reorg,
    match_category,
    match_keywords,
    normalise,
    reorg_is_corroborated,
)
from .taxonomy import RATIONALE, TIER_OF, Classification, EventType, Tier

log = logging.getLogger(__name__)


@dataclass(slots=True)
class ClassifiedAnnouncement:
    """An announcement paired with Layer 2's verdict.

    Layer 1's record is left untouched -- the classification sits alongside it
    rather than mutating it, so a re-classification never corrupts ingested data.
    """

    announcement: Announcement
    classification: Classification

    def to_dict(self, include_raw: bool = True) -> dict[str, object]:
        return {
            **self.announcement.to_dict(include_raw=include_raw),
            "classification": self.classification.to_dict(),
        }


def _rationale(event_type: EventType, suffix: str = "") -> str:
    base = RATIONALE.get(event_type, RATIONALE[EventType.UNKNOWN])
    return f"{base}{suffix}"


def classify(announcement: Announcement) -> Classification:
    """Classify one announcement into an event type and tier.

    See :mod:`scanner.classify.rules` for the precedence order. In short:
    the internal-reorg suppressor wins, then the exchange's category codes,
    then keywords -- and an unrecognised filing is flagged for review rather
    than quietly filed as noise.
    """
    text = normalise(f"{announcement.headline} {announcement.body}")
    category_hit = match_category(announcement.category, announcement.subcategory)

    # -- 1. internal reorganisation of wholly-owned entities ---------------
    is_reorg, is_contested, reorg_evidence = detect_internal_reorg(text)

    if is_reorg:
        corroborated = reorg_is_corroborated(text)
        return Classification(
            event_type=EventType.INTERNAL_REORG_WOS,
            tier=Tier.C,
            confidence=CONFIDENCE_REORG_CORROBORATED if corroborated else CONFIDENCE_REORG,
            rationale=_rationale(EventType.INTERNAL_REORG_WOS),
            matched_rules=["reorg:wholly_owned_internal"]
            + ([category_hit[0]] if category_hit else []),
            evidence=reorg_evidence,
            needs_review=not corroborated,
            is_wholly_owned_internal_reorg=True,
        )

    if is_contested:
        # Reads as both an internal reorg and a real third-party deal. Treat it
        # as M&A and flag it: wrongly suppressing a genuine acquisition is far
        # more costly than surfacing one extra filing for review.
        return Classification(
            event_type=EventType.MA_ACQUISITION,
            tier=Tier.A,
            confidence=CONFIDENCE_CONTESTED,
            rationale=_rationale(
                EventType.MA_ACQUISITION,
                " — NOTE: mentions wholly-owned entities as well, so it may be an internal "
                "reorganisation; not suppressed because a third-party deal is also indicated",
            ),
            matched_rules=["reorg:contested"] + ([category_hit[0]] if category_hit else []),
            evidence=reorg_evidence,
            needs_review=True,
        )

    # -- 2. exchange category codes ----------------------------------------
    if category_hit is not None:
        rule_name, event_type, evidence = category_hit
        if rule_name not in AMBIGUOUS_RULES:
            return Classification(
                event_type=event_type,
                tier=TIER_OF[event_type],
                confidence=CONFIDENCE_CATEGORY,
                rationale=_rationale(event_type),
                matched_rules=[rule_name],
                evidence=[evidence],
            )

        # Ambiguous code: let keywords refine it, but keep the code's verdict
        # as the fallback if they find nothing better.
        keyword_hit = match_keywords(text)
        if keyword_hit is not None and keyword_hit[1] is not event_type:
            kw_name, kw_type, kw_evidence = keyword_hit
            return Classification(
                event_type=kw_type,
                tier=TIER_OF[kw_type],
                confidence=CONFIDENCE_KEYWORD,
                rationale=_rationale(kw_type),
                matched_rules=[rule_name, kw_name],
                evidence=[evidence, kw_evidence],
            )
        return Classification(
            event_type=event_type,
            tier=TIER_OF[event_type],
            # An ambiguous code with nothing to corroborate it is a weaker call
            # than an unambiguous one.
            confidence=CONFIDENCE_KEYWORD,
            matched_rules=[rule_name],
            rationale=_rationale(event_type),
            evidence=[evidence],
            needs_review=True,
        )

    # -- 3. keywords only ---------------------------------------------------
    keyword_hit = match_keywords(text)
    if keyword_hit is not None:
        kw_name, kw_type, kw_evidence = keyword_hit
        return Classification(
            event_type=kw_type,
            tier=TIER_OF[kw_type],
            confidence=CONFIDENCE_KEYWORD,
            rationale=_rationale(kw_type),
            matched_rules=[kw_name],
            evidence=[kw_evidence],
        )

    # -- 4. unknown: flagged, never silently suppressed ---------------------
    log.debug(
        "Unclassified: source=%s category=%r subcategory=%r headline=%r",
        announcement.source,
        announcement.category,
        announcement.subcategory,
        announcement.headline[:120],
    )
    return Classification(
        event_type=EventType.UNKNOWN,
        tier=Tier.UNKNOWN,
        confidence=CONFIDENCE_UNKNOWN,
        rationale=_rationale(EventType.UNKNOWN),
        needs_review=True,
    )


def classify_all(announcements: Iterable[Announcement]) -> list[ClassifiedAnnouncement]:
    return [ClassifiedAnnouncement(a, classify(a)) for a in announcements]


def tier_counts(classified: Sequence[ClassifiedAnnouncement]) -> dict[str, int]:
    """Tier histogram, for the run summary and the notebook."""
    counts = {tier.value: 0 for tier in Tier}
    for item in classified:
        counts[item.classification.tier.value] += 1
    return counts


def coverage_summary(classified: Sequence[ClassifiedAnnouncement]) -> dict[str, object]:
    """How much of the day the rules actually understood.

    ``unknown_rate`` is the honest measure of the rule table's coverage. It is
    reported rather than hidden, because an unknown is an unjudged filing, not
    a suppressed one.
    """
    total = len(classified)
    unknown = sum(1 for c in classified if c.classification.event_type is EventType.UNKNOWN)
    review = sum(1 for c in classified if c.classification.needs_review)
    return {
        "total": total,
        "tier_counts": tier_counts(classified),
        "unknown": unknown,
        "unknown_rate": round(unknown / total, 3) if total else 0.0,
        "needs_review": review,
        "value_events": sum(1 for c in classified if c.classification.is_value_event),
        "suppressed_noise": sum(1 for c in classified if c.classification.tier is Tier.C),
    }
