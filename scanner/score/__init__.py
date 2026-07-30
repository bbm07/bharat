"""Layer 3: materiality scoring.

Signed score in [-100, +100] from base weight, magnitude vs fundamentals,
surprise and source reliability. Consumes Layer 2's classification -- it does not
re-classify.
"""

from .amounts import Amount, RatingChange, largest_amount, parse_amounts, parse_rating_change
from .direction import AMBIGUOUS, NEGATIVE, POSITIVE, direction_label, infer_direction
from .engine import (
    MAGNITUDE_BASIS,
    Score,
    ScoredAnnouncement,
    rank,
    score_all,
    score_one,
    score_summary,
)
from .fundamentals import Fundamentals, FundamentalsStore
from .weights import ScoringWeights

__all__ = [
    "Amount",
    "RatingChange",
    "Score",
    "ScoredAnnouncement",
    "Fundamentals",
    "FundamentalsStore",
    "ScoringWeights",
    "MAGNITUDE_BASIS",
    "POSITIVE",
    "NEGATIVE",
    "AMBIGUOUS",
    "direction_label",
    "infer_direction",
    "largest_amount",
    "parse_amounts",
    "parse_rating_change",
    "score_one",
    "score_all",
    "score_summary",
    "rank",
]
