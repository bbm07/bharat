"""Layer 2: event classification (event_type + tier).

Rule-based today. Classification answers "is this a real event, and what kind?"
-- direction and magnitude are deliberately left to Layer 3.
"""

from .engine import (
    ClassifiedAnnouncement,
    classify,
    classify_all,
    coverage_summary,
    tier_counts,
)
from .taxonomy import RATIONALE, TIER_OF, Classification, EventType, Tier

__all__ = [
    "Classification",
    "ClassifiedAnnouncement",
    "EventType",
    "Tier",
    "TIER_OF",
    "RATIONALE",
    "classify",
    "classify_all",
    "coverage_summary",
    "tier_counts",
]
