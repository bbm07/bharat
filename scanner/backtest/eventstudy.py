"""Layer 6: the event study — does |score| ordering predict anything?

For each historically flagged event, compute the cumulative abnormal return over
a window of trading days around the announcement, then rank-correlate the score
against the realised move.

Abnormal return uses the **market-adjusted** model by default::

    AR_t = r_stock,t - beta * r_benchmark,t        (beta = 1.0 unless estimated)

Market-adjusted (beta fixed at 1) is the honest default for this dataset: proper
beta estimation needs a clean estimation window well before the event, and with a
handful of events an estimated beta adds noise rather than precision. Beta
estimation is available and off by default, and whichever was used is recorded on
the result.

What this module must never do is report a flattering number. Sample size,
p-value from a permutation test, and how many events had to be dropped for
missing prices are all part of the output.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Sequence

from .prices import PriceStore, Series, effective_event_day
from .stats import MIN_USEFUL_SAMPLE, Correlation, correlate, mean, stdev

log = logging.getLogger(__name__)

#: The brief's window: one session before through five after.
DEFAULT_WINDOW = (-1, 5)

#: Sessions used to estimate beta, ending well before the event window.
DEFAULT_ESTIMATION_WINDOW = 120
MIN_ESTIMATION_SESSIONS = 40


@dataclass(slots=True)
class EventOutcome:
    """One event's realised abnormal return."""

    symbol: str
    event_date: date
    score: float
    abs_score: float
    direction: int
    tier: str
    event_type: str
    car: float  # cumulative abnormal return over the window
    raw_return: float  # cumulative simple return, for context
    benchmark_return: float
    beta: float
    sessions_used: int
    #: Signed CAR aligned to the prediction: positive when the move went the way
    #: the score said it would.
    def signed_agreement(self) -> float | None:
        if self.direction == 0:
            return None
        return self.car * self.direction

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "event_date": self.event_date.isoformat(),
            "score": round(self.score, 2),
            "abs_score": round(self.abs_score, 2),
            "direction": self.direction,
            "tier": self.tier,
            "event_type": self.event_type,
            "car": round(self.car, 5),
            "car_pct": round(self.car * 100, 3),
            "raw_return": round(self.raw_return, 5),
            "benchmark_return": round(self.benchmark_return, 5),
            "beta": round(self.beta, 3),
            "sessions_used": self.sessions_used,
        }


@dataclass(slots=True)
class EventStudyResult:
    """The verdict, with everything needed to distrust it."""

    window: tuple[int, int]
    outcomes: list[EventOutcome] = field(default_factory=list)
    #: Why events were excluded, e.g. {"no_price_series": 4, "window_incomplete": 2}
    skipped: dict[str, int] = field(default_factory=dict)
    magnitude_correlation: Correlation | None = None  # |score| vs |CAR|
    direction_correlation: Correlation | None = None  # signed score vs signed CAR
    beta_model: str = "market_adjusted_beta_1"
    error: str | None = None  # set when the study could not run at all

    @property
    def n(self) -> int:
        return len(self.outcomes)

    @property
    def ran(self) -> bool:
        return self.error is None and self.n > 0

    @property
    def direction_hit_rate(self) -> float | None:
        """Fraction of directional calls whose CAR went the predicted way."""
        directional = [o for o in self.outcomes if o.direction != 0]
        if not directional:
            return None
        hits = sum(1 for o in directional if (o.car > 0) == (o.direction > 0))
        return hits / len(directional)

    def mean_car(self, only_direction: int | None = None) -> float | None:
        subset = [
            o.car for o in self.outcomes if only_direction is None or o.direction == only_direction
        ]
        return mean(subset) if subset else None

    def verdict(self) -> str:
        """The honest bottom line. Deliberately hard to quote out of context."""
        if self.error:
            return f"Event study did not run: {self.error}"
        if self.n == 0:
            return "Event study produced no usable events — no conclusion possible."
        lines = [
            f"n = {self.n} events over a [{self.window[0]:+d}, {self.window[1]:+d}] session window "
            f"({self.beta_model})."
        ]
        if self.magnitude_correlation:
            lines.append(f"|score| vs |CAR|: {self.magnitude_correlation.verdict()}")
        if self.direction_correlation:
            lines.append(f"signed score vs signed CAR: {self.direction_correlation.verdict()}")
        hit_rate = self.direction_hit_rate
        if hit_rate is not None:
            lines.append(f"directional hit rate: {hit_rate:.0%} of directional calls")
        if self.n < MIN_USEFUL_SAMPLE:
            lines.append(
                f"CONCLUSION: nothing can be concluded. n={self.n} is far below the "
                f"{MIN_USEFUL_SAMPLE} paired observations needed for even a weak claim. "
                f"This run validates the plumbing, not the model."
            )
        elif not (self.magnitude_correlation and self.magnitude_correlation.is_significant):
            lines.append(
                "CONCLUSION: no statistically significant relationship between |score| and "
                "realised abnormal return. On this evidence the scoring has no demonstrated edge."
            )
        else:
            lines.append(
                "CONCLUSION: a statistically significant relationship is present. Check the "
                "effect size before treating it as tradeable, and re-run out of sample."
            )
        return "\n".join(lines)

    def to_dict(self) -> dict[str, object]:
        return {
            "window": list(self.window),
            "beta_model": self.beta_model,
            "n": self.n,
            "error": self.error,
            "skipped": dict(self.skipped),
            "magnitude_correlation": (
                self.magnitude_correlation.to_dict() if self.magnitude_correlation else None
            ),
            "direction_correlation": (
                self.direction_correlation.to_dict() if self.direction_correlation else None
            ),
            "direction_hit_rate": self.direction_hit_rate,
            "mean_car": self.mean_car(),
            "mean_car_positive_calls": self.mean_car(1),
            "mean_car_negative_calls": self.mean_car(-1),
            "car_stdev": stdev([o.car for o in self.outcomes]) if self.outcomes else None,
            "sample_is_adequate": self.n >= MIN_USEFUL_SAMPLE,
            "verdict": self.verdict(),
            "outcomes": [o.to_dict() for o in self.outcomes],
        }


def _estimate_beta(
    stock: Series, benchmark: Series, event_index: int, sessions: int
) -> tuple[float, bool]:
    """OLS beta over sessions ending before the event window.

    Returns ``(beta, estimated)``; falls back to 1.0 when there is not enough
    clean history, rather than fitting to a handful of points.
    """
    end = event_index - 2  # leave a gap so the pre-event day is not in the estimation
    start = max(1, end - sessions)
    if end - start < MIN_ESTIMATION_SESSIONS:
        return 1.0, False

    stock_dates = stock.dates[start:end]
    stock_returns: list[float] = []
    bench_returns: list[float] = []
    for i, day in enumerate(stock_dates, start=start):
        b_index = benchmark.index_on_or_after(day)
        if b_index is None or b_index == 0 or benchmark.dates[b_index] != day:
            continue
        s_prev, s_now = stock.closes[i - 1], stock.closes[i]
        b_prev, b_now = benchmark.closes[b_index - 1], benchmark.closes[b_index]
        if not s_prev or not b_prev:
            continue
        stock_returns.append(s_now / s_prev - 1.0)
        bench_returns.append(b_now / b_prev - 1.0)

    if len(stock_returns) < MIN_ESTIMATION_SESSIONS:
        return 1.0, False
    mb = mean(bench_returns)
    ms = mean(stock_returns)
    variance = sum((b - mb) ** 2 for b in bench_returns)
    if variance == 0:
        return 1.0, False
    covariance = sum((b - mb) * (s - ms) for b, s in zip(bench_returns, stock_returns))
    return covariance / variance, True


def compute_car(
    stock: Series,
    benchmark: Series,
    event_day: date,
    window: tuple[int, int] = DEFAULT_WINDOW,
    beta: float = 1.0,
) -> tuple[float, float, float, int] | None:
    """Cumulative abnormal return over ``window`` trading days around the event.

    Offsets are positions in the price series, so weekends and holidays are
    naturally excluded. Returns ``None`` when the window does not fit in the
    available history -- a truncated window is not comparable to a full one and
    must be dropped rather than silently shortened.
    """
    event_index = stock.index_on_or_after(event_day)
    if event_index is None:
        return None

    start_offset, end_offset = window
    first = event_index + start_offset
    last = event_index + end_offset
    # `first - 1` is needed for the first day's return.
    if first - 1 < 0 or last >= len(stock):
        return None

    car = 0.0
    raw = 0.0
    bench_total = 0.0
    sessions = 0
    for i in range(first, last + 1):
        day = stock.dates[i]
        b_index = benchmark.index_on_or_after(day)
        if b_index is None or b_index == 0 or benchmark.dates[b_index] != day:
            # No matching benchmark session: skip the day rather than treating the
            # benchmark return as zero, which would inflate the abnormal return.
            continue
        s_prev, s_now = stock.closes[i - 1], stock.closes[i]
        b_prev, b_now = benchmark.closes[b_index - 1], benchmark.closes[b_index]
        if not s_prev or not b_prev:
            continue
        stock_return = s_now / s_prev - 1.0
        bench_return = b_now / b_prev - 1.0
        car += stock_return - beta * bench_return
        raw += stock_return
        bench_total += bench_return
        sessions += 1

    if sessions == 0:
        return None
    return car, raw, bench_total, sessions


def run_event_study(
    scored: Sequence[Any],
    prices: PriceStore,
    *,
    window: tuple[int, int] = DEFAULT_WINDOW,
    estimate_beta: bool = False,
    tiers: tuple[str, ...] = ("A",),
    permutations: int = 2000,
) -> EventStudyResult:
    """Run the study over scored announcements.

    ``tiers`` defaults to Tier A only, matching the brief ("for historically
    flagged Tier A events"). Rows that scored zero are excluded -- there is no
    prediction to test.
    """
    result = EventStudyResult(
        window=window,
        beta_model="market_model_estimated_beta" if estimate_beta else "market_adjusted_beta_1",
    )

    if len(prices) == 0:
        result.error = "no price data loaded — populate scoring/backtest prices from NSE bhavcopy"
        return result
    benchmark = prices.benchmark_series
    if benchmark is None or len(benchmark) < 2:
        result.error = (
            f"no usable benchmark series {prices.benchmark!r} in the price data — "
            f"abnormal returns need one"
        )
        return result

    def note(reason: str) -> None:
        result.skipped[reason] = result.skipped.get(reason, 0) + 1

    for item in scored:
        ann, cls, score = item.announcement, item.classification, item.score
        if cls.tier.value not in tiers:
            note("tier_excluded")
            continue
        if score.abs_value == 0:
            note("no_prediction")
            continue

        event_day = effective_event_day(ann.disclosed_at)
        if event_day is None:
            note("no_disclosure_timestamp")
            continue

        series = prices.get(ann.nse_symbol)
        if series is None:
            # BSE-only rows have no symbol; the price file is symbol-keyed.
            note("no_price_series")
            continue

        event_index = series.index_on_or_after(event_day)
        if event_index is None:
            note("event_after_price_history")
            continue

        beta, estimated = (
            _estimate_beta(series, benchmark, event_index, DEFAULT_ESTIMATION_WINDOW)
            if estimate_beta
            else (1.0, False)
        )
        if estimate_beta and not estimated:
            note("beta_not_estimable_used_1.0")

        computed = compute_car(series, benchmark, event_day, window, beta)
        if computed is None:
            note("window_incomplete")
            continue
        car, raw, bench_total, sessions = computed

        result.outcomes.append(
            EventOutcome(
                symbol=ann.nse_symbol or "",
                event_date=series.dates[event_index],
                score=score.value,
                abs_score=score.abs_value,
                direction=score.direction,
                tier=cls.tier.value,
                event_type=cls.event_type.value,
                car=car,
                raw_return=raw,
                benchmark_return=bench_total,
                beta=beta,
                sessions_used=sessions,
            )
        )

    if result.outcomes:
        result.magnitude_correlation = correlate(
            [o.abs_score for o in result.outcomes],
            [abs(o.car) for o in result.outcomes],
            permutations=permutations,
        )
        directional = [o for o in result.outcomes if o.direction != 0]
        if len(directional) >= 2:
            result.direction_correlation = correlate(
                [o.score for o in directional],
                [o.car for o in directional],
                permutations=permutations,
            )

    return result
