from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from scanner.backtest import (
    DEFAULT_WINDOW,
    MIN_USEFUL_SAMPLE,
    PriceStore,
    Series,
    compute_car,
    correlate,
    effective_event_day,
    pearson,
    ranks,
    run_event_study,
    spearman,
)
from scanner.backtest.prices import MARKET_CLOSE
from scanner.classify import classify_all
from scanner.models import IST, Announcement
from scanner.score import Fundamentals, FundamentalsStore, score_all

FIXTURES = Path(__file__).resolve().parent / "fixtures"


# ===========================================================================
# Statistics
# ===========================================================================


def test_ranks_average_ties():
    assert ranks([10, 20, 30]) == [1.0, 2.0, 3.0]
    assert ranks([10, 20, 20, 30]) == [1.0, 2.5, 2.5, 4.0]


def test_pearson_perfect_and_inverse():
    assert pearson([1, 2, 3], [2, 4, 6]) == pytest.approx(1.0)
    assert pearson([1, 2, 3], [6, 4, 2]) == pytest.approx(-1.0)


def test_pearson_with_no_variance_is_zero_not_nan():
    assert pearson([1, 1, 1], [1, 2, 3]) == 0.0


def test_spearman_is_monotonic_not_linear():
    """Rank correlation catches a monotone but curved relationship."""
    xs = [1, 2, 3, 4, 5]
    ys = [1, 4, 9, 16, 25]
    assert spearman(xs, ys) == pytest.approx(1.0)
    assert pearson(xs, ys) < 1.0


def test_correlate_reports_n_and_a_verdict():
    result = correlate([1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 5, 6], permutations=200)
    assert result.n == 6
    assert result.coefficient == pytest.approx(1.0)
    assert result.p_value is not None
    assert "too small" in result.verdict()  # n=6 must not read as evidence


def test_small_sample_is_flagged_inadequate():
    result = correlate(list(range(10)), list(range(10)), permutations=100)
    assert result.sample_is_adequate is False
    assert result.n < MIN_USEFUL_SAMPLE


def test_large_random_sample_is_not_significant():
    """A null relationship must not produce a significant p-value."""
    import random

    rng = random.Random(7)
    xs = [rng.random() for _ in range(80)]
    ys = [rng.random() for _ in range(80)]
    result = correlate(xs, ys, permutations=500)
    assert abs(result.coefficient) < 0.3
    assert result.is_significant is False


def test_strong_relationship_in_a_large_sample_is_significant():
    import random

    rng = random.Random(11)
    xs = [rng.random() for _ in range(80)]
    ys = [x * 3 + rng.gauss(0, 0.05) for x in xs]
    result = correlate(xs, ys, permutations=500)
    assert result.coefficient > 0.8
    assert result.is_significant is True
    assert result.sample_is_adequate is True


def test_p_value_is_never_exactly_zero():
    """+1 smoothing: a finite permutation set cannot prove p=0."""
    result = correlate(list(range(40)), list(range(40)), permutations=200)
    assert result.p_value > 0


def test_tiny_sample_gets_no_p_value():
    assert correlate([1, 2, 3], [1, 2, 3]).p_value is None


def test_mismatched_lengths_raise():
    with pytest.raises(ValueError):
        correlate([1, 2, 3], [1, 2])


# ===========================================================================
# Prices
# ===========================================================================


def test_loads_price_csv():
    store = PriceStore.from_csv(FIXTURES / "prices_sample.csv")
    assert len(store) == 9
    assert store.has_benchmark
    reliance = store.get("RELIANCE")
    assert len(reliance) == 200
    assert reliance.dates == sorted(reliance.dates)


def test_missing_price_file_is_empty_not_fatal(tmp_path, caplog):
    with caplog.at_level("WARNING"):
        store = PriceStore.from_csv(tmp_path / "absent.csv")
    assert len(store) == 0
    assert store.has_benchmark is False
    assert "cannot run" in caplog.text


def test_bad_rows_are_skipped(tmp_path):
    csv_path = tmp_path / "p.csv"
    csv_path.write_text(
        "date,symbol,close\n"
        "2026-01-01,X,100\n"
        "not-a-date,X,101\n"
        "2026-01-02,X,\n"
        "2026-01-03,X,0\n"       # a zero close is bad data, not a price
        "2026-01-06,X,102\n",
        encoding="utf-8",
    )
    store = PriceStore.from_csv(csv_path)
    assert len(store.get("X")) == 2


def test_duplicate_sessions_are_deduplicated(tmp_path):
    csv_path = tmp_path / "p.csv"
    csv_path.write_text(
        "date,symbol,close\n2026-01-01,X,100\n2026-01-01,X,105\n", encoding="utf-8"
    )
    series = PriceStore.from_csv(csv_path).get("X")
    assert len(series) == 1
    assert series.closes == [105.0]


def test_index_on_or_after_skips_non_trading_days():
    series = Series("X", [date(2026, 1, 2), date(2026, 1, 5)], [100.0, 101.0])
    # 3rd and 4th are a weekend: the next session is the 5th
    assert series.index_on_or_after(date(2026, 1, 3)) == 1
    assert series.index_on_or_after(date(2026, 1, 5)) == 1
    assert series.index_on_or_after(date(2026, 1, 6)) is None


# -- the post-close rule ----------------------------------------------------


def test_post_close_disclosure_moves_to_the_next_day():
    """A filing after 15:30 IST cannot have moved that day's close.

    Getting this wrong shifts the whole window and measures the announcement-day
    return before the news was public.
    """
    after = datetime(2026, 7, 29, 18, 22, tzinfo=IST)
    assert effective_event_day(after) == date(2026, 7, 30)


def test_intraday_disclosure_uses_the_same_day():
    assert effective_event_day(datetime(2026, 7, 29, 11, 18, tzinfo=IST)) == date(2026, 7, 29)


def test_exactly_at_the_close_counts_as_after():
    at_close = datetime(2026, 7, 29, MARKET_CLOSE.hour, MARKET_CLOSE.minute, tzinfo=IST)
    assert effective_event_day(at_close) == date(2026, 7, 30)


def test_no_timestamp_yields_no_event_day():
    assert effective_event_day(None) is None


# ===========================================================================
# CAR computation
# ===========================================================================


def _flat_series(symbol, n=40, start_price=100.0, daily=0.0):
    days, closes, price = [], [], start_price
    day = date(2026, 3, 2)
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
            closes.append(round(price, 4))
            price *= 1 + daily
        day += timedelta(days=1)
    return Series(symbol, days, closes)


def test_car_is_zero_when_stock_tracks_the_benchmark():
    stock = _flat_series("X", daily=0.01)
    bench = _flat_series("NIFTY", daily=0.01)
    car, raw, bench_total, sessions = compute_car(stock, bench, stock.dates[10], (-1, 5))
    assert car == pytest.approx(0.0, abs=1e-9)
    assert raw > 0  # the stock did move
    assert bench_total == pytest.approx(raw, abs=1e-9)
    assert sessions == 7  # -1..+5 inclusive


def test_car_captures_outperformance():
    stock = _flat_series("X", daily=0.02)
    bench = _flat_series("NIFTY", daily=0.01)
    car, _, _, sessions = compute_car(stock, bench, stock.dates[10], (-1, 5))
    assert car > 0
    assert car == pytest.approx(sessions * 0.01, abs=1e-3)


def test_window_uses_trading_days_not_calendar_days():
    stock = _flat_series("X", n=40, daily=0.01)
    bench = _flat_series("NIFTY", n=40, daily=0.0)
    _, _, _, sessions = compute_car(stock, bench, stock.dates[10], (-1, 5))
    assert sessions == 7
    # the window spans more than 7 calendar days because of weekends
    assert (stock.dates[15] - stock.dates[9]).days > 7


def test_incomplete_window_is_dropped_not_truncated():
    """A short window is not comparable to a full one."""
    stock = _flat_series("X", n=10)
    bench = _flat_series("NIFTY", n=10)
    assert compute_car(stock, bench, stock.dates[8], (-1, 5)) is None  # runs off the end
    assert compute_car(stock, bench, stock.dates[0], (-1, 5)) is None  # no prior close


def test_event_after_price_history_returns_none():
    stock = _flat_series("X", n=10)
    bench = _flat_series("NIFTY", n=10)
    assert compute_car(stock, bench, date(2030, 1, 1), (-1, 5)) is None


def test_beta_scales_the_expected_return():
    stock = _flat_series("X", daily=0.02)
    bench = _flat_series("NIFTY", daily=0.01)
    car_beta1, *_ = compute_car(stock, bench, stock.dates[10], (-1, 5), beta=1.0)
    car_beta2, *_ = compute_car(stock, bench, stock.dates[10], (-1, 5), beta=2.0)
    assert car_beta2 < car_beta1


# ===========================================================================
# The study end to end
# ===========================================================================


def _event(symbol, headline, subcategory, when, source_id="e"):
    return Announcement(
        source="NSE",
        source_id=f"{symbol}-{source_id}",
        source_reliability=1.0,
        company_name=symbol,
        nse_symbol=symbol,
        subcategory=subcategory,
        headline=headline,
        disclosed_at=when,
    )


@pytest.fixture
def prices():
    return PriceStore.from_csv(FIXTURES / "prices_sample.csv")


@pytest.fixture
def fundamentals():
    return FundamentalsStore.from_csv(FIXTURES / "fundamentals_sample.csv")


def _scored_events(prices, fundamentals, count=8):
    sessions = prices.get("RELIANCE").dates
    symbols = ["RELIANCE", "LT", "SBIN", "TATAMOTORS", "SMALLCAP", "TCS", "HCLTECH", "NTPC"]
    announcements = []
    for i in range(count):
        symbol = symbols[i % len(symbols)]
        day = sessions[40 + i * 5]
        announcements.append(
            _event(
                symbol,
                "Received a Letter of Award for an order worth Rs. 4,250 Crore.",
                "Award of Order / Receipt of Order",
                datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST),
                source_id=str(i),
            )
        )
    return score_all(classify_all(announcements), fundamentals)


def test_study_runs_and_reports_n(prices, fundamentals):
    scored = _scored_events(prices, fundamentals)
    result = run_event_study(scored, prices, permutations=200)
    assert result.ran
    assert result.n > 0
    assert result.window == DEFAULT_WINDOW
    assert result.beta_model == "market_adjusted_beta_1"


def test_study_refuses_to_claim_edge_on_a_tiny_sample(prices, fundamentals):
    """The honesty bar: n=8 must not read as evidence of anything."""
    result = run_event_study(_scored_events(prices, fundamentals), prices, permutations=200)
    verdict = result.verdict()
    assert "nothing can be concluded" in verdict
    assert str(MIN_USEFUL_SAMPLE) in verdict
    assert "validates the plumbing, not the model" in verdict
    assert result.to_dict()["sample_is_adequate"] is False


def test_study_without_prices_reports_why_not(prices, fundamentals):
    # Real events, but no price data to evaluate them against.
    result = run_event_study(_scored_events(prices, fundamentals), PriceStore())
    assert result.ran is False
    assert "no price data loaded" in result.error
    assert "bhavcopy" in result.error
    assert "did not run" in result.verdict()


def test_study_without_a_benchmark_reports_why_not(prices, fundamentals):
    no_bench = PriceStore([prices.get("RELIANCE")], benchmark="NIFTY")
    result = run_event_study(_scored_events(prices, fundamentals), no_bench)
    assert result.ran is False
    assert "benchmark" in result.error


def test_skipped_events_are_counted_with_reasons(prices, fundamentals):
    sessions = prices.get("RELIANCE").dates
    day = sessions[50]
    announcements = [
        # Tier C: no prediction to test
        _event("RELIANCE", "Intimation of board meeting.", "Board Meeting Intimation",
               datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST), "c"),
        # a symbol with no price series
        _event("GHOSTCO", "Received an order worth Rs. 900 Crore.",
               "Award of Order / Receipt of Order",
               datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST), "g"),
        # an event too close to the end of history for a full window
        _event("LT", "Received an order worth Rs. 900 Crore.",
               "Award of Order / Receipt of Order",
               datetime(sessions[-1].year, sessions[-1].month, sessions[-1].day, 11, 0, tzinfo=IST), "w"),
    ]
    scored = score_all(classify_all(announcements), fundamentals)
    result = run_event_study(scored, prices, permutations=100)

    assert result.skipped.get("tier_excluded") == 1
    assert result.skipped.get("no_price_series") == 1
    assert result.skipped.get("window_incomplete") == 1
    assert result.n == 0


def test_bse_only_rows_are_skipped_with_a_reason(prices, fundamentals):
    """The price file is symbol-keyed; a BSE row has no symbol."""
    day = prices.get("RELIANCE").dates[50]
    bse_row = Announcement(
        source="BSE", source_id="b", source_reliability=1.0, company_name="Reliance Industries Ltd",
        bse_scrip_code="500325", subcategory="Award of Order / Receipt of Order",
        headline="Received an order worth Rs. 4,250 Crore.",
        disclosed_at=datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST),
    )
    result = run_event_study(score_all(classify_all([bse_row]), fundamentals), prices)
    assert result.skipped.get("no_price_series") == 1


def test_outcomes_serialise_with_car_and_context(prices, fundamentals):
    result = run_event_study(_scored_events(prices, fundamentals), prices, permutations=100)
    row = result.to_dict()["outcomes"][0]
    assert {"symbol", "car", "car_pct", "raw_return", "benchmark_return", "beta",
            "sessions_used", "score"} <= set(row)
    assert row["beta"] == 1.0


def test_direction_hit_rate_is_reported(prices, fundamentals):
    result = run_event_study(_scored_events(prices, fundamentals), prices, permutations=100)
    hit_rate = result.direction_hit_rate
    assert hit_rate is not None
    assert 0.0 <= hit_rate <= 1.0


def test_beta_estimation_falls_back_when_history_is_short(prices, fundamentals):
    """A beta fitted to a handful of points is noise; fall back to 1.0."""
    sessions = prices.get("RELIANCE").dates
    day = sessions[5]  # too early for a clean estimation window
    ann = _event("RELIANCE", "Received an order worth Rs. 4,250 Crore.",
                 "Award of Order / Receipt of Order",
                 datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST))
    result = run_event_study(score_all(classify_all([ann]), fundamentals), prices,
                             estimate_beta=True, permutations=100)
    assert result.beta_model == "market_model_estimated_beta"
    assert result.skipped.get("beta_not_estimable_used_1.0") == 1
    if result.outcomes:
        assert result.outcomes[0].beta == 1.0


def test_beta_is_estimated_when_history_allows(prices, fundamentals):
    sessions = prices.get("RELIANCE").dates
    day = sessions[170]
    ann = _event("RELIANCE", "Received an order worth Rs. 4,250 Crore.",
                 "Award of Order / Receipt of Order",
                 datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST))
    result = run_event_study(score_all(classify_all([ann]), fundamentals), prices,
                             estimate_beta=True, permutations=100)
    assert "beta_not_estimable_used_1.0" not in result.skipped
    assert result.outcomes[0].beta != 1.0  # a fitted value, not the fallback


def test_correlations_are_computed_when_there_are_enough_events(prices, fundamentals):
    result = run_event_study(_scored_events(prices, fundamentals), prices, permutations=100)
    assert result.magnitude_correlation is not None
    assert result.magnitude_correlation.method == "spearman"
    assert result.magnitude_correlation.n == result.n


def test_study_detects_a_real_effect_when_one_exists():
    """The power check: a study that always says "no edge" proves nothing.

    Build prices where the post-event move is proportional to the score, and
    confirm the machinery finds it. Without this, `test_study_refuses_to_claim_
    edge_on_a_tiny_sample` could pass on a study that is simply broken.
    """
    from scanner.score.engine import Score, ScoredAnnouncement
    from scanner.classify.taxonomy import Classification, EventType, Tier

    # 200 weekday sessions, flat benchmark so CAR == the stock's own move.
    days, day = [], date(2026, 1, 1)
    while len(days) < 200:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    bench = Series("NIFTY", days, [1000.0] * len(days))

    store = PriceStore([bench])
    scored = []
    for i in range(40):
        symbol = f"SYM{i:02d}"
        event_index = 40 + i * 3
        # Score from 10 to 100; the drift after the event scales with it.
        score_value = 10 + (i % 10) * 10
        drift = score_value / 100 * 0.01  # up to 1% per session
        closes = [100.0]
        for pos in range(1, len(days)):
            step = drift if event_index <= pos <= event_index + 5 else 0.0
            closes.append(closes[-1] * (1 + step))
        store.add(Series(symbol, days, closes))

        event_day = days[event_index]
        ann = Announcement(
            source="NSE", source_id=symbol, source_reliability=1.0, company_name=symbol,
            nse_symbol=symbol, subcategory="Award of Order / Receipt of Order",
            headline="Order win", disclosed_at=datetime(
                event_day.year, event_day.month, event_day.day, 11, 0, tzinfo=IST),
        )
        classification = Classification(
            event_type=EventType.ORDER_WIN, tier=Tier.A, confidence=0.9, rationale="test"
        )
        scored.append(ScoredAnnouncement(ann, classification, Score(
            value=float(score_value), confidence=0.9, direction=1, rationale="test"
        )))

    result = run_event_study(scored, store, permutations=1000)
    assert result.n == 40
    assert result.magnitude_correlation.coefficient > 0.8
    assert result.magnitude_correlation.is_significant is True
    assert "significant relationship is present" in result.verdict()
    assert result.direction_hit_rate == 1.0


def test_result_dict_is_json_serialisable(prices, fundamentals):
    import json

    result = run_event_study(_scored_events(prices, fundamentals), prices, permutations=100)
    assert json.dumps(result.to_dict())


def test_shipped_config_backtest_section_is_valid():
    from scanner.config import Config

    config = Config.load()
    assert config.backtest_window == (-1, 5)
    assert config.prices_csv is not None
    assert config.backtest["benchmark"] == "NIFTY"
    assert config.backtest["estimate_beta"] is False  # honest default on small samples
    assert config.backtest["tiers"] == ["A"]


def test_cli_backtest_warns_on_a_single_day(monkeypatch, capsys, caplog, tmp_path):
    """A one-day backtest cannot validate anything; say so."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_ingest import StubSource, ann as make_ann
    from scanner.cli import main

    order = make_ann(sid="o", headline="Received an order worth Rs. 4,250 Crore.")
    order.subcategory = "Award of Order / Receipt of Order"
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [order])])
    monkeypatch.setattr("scanner.config.Config.prices_csv",
                        property(lambda self: tmp_path / "absent.csv"))

    with caplog.at_level("WARNING"):
        main(["--date", "2026-07-29", "--backtest", "--dry-run"])

    assert "cannot validate anything" in caplog.text
    # and with no price file, the study reports why it could not run
    assert "did not run" in capsys.readouterr().out


def test_zero_events_produces_no_conclusion(prices):
    result = run_event_study([], prices, permutations=10)
    assert result.n == 0
    assert "no conclusion possible" in result.verdict()
