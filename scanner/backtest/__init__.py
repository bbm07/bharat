"""Layer 6: event-study validation.

The layer that decides whether Layers 2-5 are worth trusting. Everything here is
built to make a weak result visible rather than quotable.
"""

from .eventstudy import (
    DEFAULT_WINDOW,
    EventOutcome,
    EventStudyResult,
    compute_car,
    run_event_study,
)
from .prices import DEFAULT_BENCHMARK, MARKET_CLOSE, PriceStore, Series, effective_event_day
from .stats import MIN_USEFUL_SAMPLE, Correlation, correlate, pearson, ranks, spearman

__all__ = [
    "DEFAULT_BENCHMARK",
    "DEFAULT_WINDOW",
    "MARKET_CLOSE",
    "MIN_USEFUL_SAMPLE",
    "Correlation",
    "EventOutcome",
    "EventStudyResult",
    "PriceStore",
    "Series",
    "compute_car",
    "correlate",
    "effective_event_day",
    "pearson",
    "ranks",
    "run_event_study",
    "spearman",
]
