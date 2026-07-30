"""Daily price history for the event study.

Loaded from CSV rather than fetched: NSE bhavcopy is the intended upstream, and
the user already maintains that pipeline. Expected columns (aliases tolerated):

    date, symbol, close    [, benchmark_close]

The benchmark series is stored under its own symbol (default ``NIFTY``), so one
file can hold both stocks and the index.

Two things this module is careful about:

* **Trading days, not calendar days.** A [-1, +5] window means five *sessions*
  after the event, and Indian markets close for weekends plus a long list of
  holidays. Offsets are computed by position in the actual price series, so a
  missing session is simply not a session.
* **Post-close announcements belong to the next session.** A filing disseminated
  at 18:22 IST cannot affect that day's close. Day 0 is the first session whose
  close could have reacted to the news.
"""

from __future__ import annotations

import logging
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Iterable

from ..utils.io import ENCODING

log = logging.getLogger(__name__)

#: NSE continuous session ends at 15:30 IST. A disclosure at or after this could
#: not have moved the same day's closing price.
MARKET_CLOSE = time(15, 30)

DEFAULT_BENCHMARK = "NIFTY"

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "timestamp", "trade_date", "tradingdate", "dt"),
    "symbol": ("symbol", "nse_symbol", "ticker", "scrip"),
    "close": ("close", "close_price", "closing_price", "last", "ltp"),
}

_DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y", "%d/%m/%Y", "%Y%m%d")


def _pick(row: dict[str, Any], field_name: str) -> Any:
    lowered = {str(k).strip().lower(): v for k, v in row.items()}
    for alias in COLUMN_ALIASES.get(field_name, ()):
        if alias in lowered and str(lowered[alias]).strip() not in ("", "-"):
            return lowered[alias]
    return None


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    log.debug("Unparseable price date: %r", value)
    return None


def _parse_close(value: Any) -> float | None:
    text = str(value or "").strip().replace(",", "").replace("₹", "")
    if not text or text in {"-", "NA", "nan"}:
        return None
    try:
        close = float(text)
    except ValueError:
        return None
    # A zero or negative close is bad data, not a price.
    return close if close > 0 else None


@dataclass(slots=True)
class Series:
    """One symbol's closing prices, in ascending date order."""

    symbol: str
    dates: list[date] = field(default_factory=list)
    closes: list[float] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.dates)

    def index_on_or_after(self, day: date) -> int | None:
        """Position of the first session on or after ``day``."""
        position = bisect_left(self.dates, day)
        return position if position < len(self.dates) else None

    def simple_returns(self) -> list[float | None]:
        """Close-to-close returns; the first session has no prior close."""
        out: list[float | None] = [None]
        for previous, current in zip(self.closes, self.closes[1:]):
            out.append((current / previous) - 1.0 if previous else None)
        return out


class PriceStore:
    """Closing prices for many symbols plus a benchmark."""

    def __init__(self, series: Iterable[Series] = (), benchmark: str = DEFAULT_BENCHMARK):
        self._series: dict[str, Series] = {}
        self.benchmark = benchmark.upper()
        for item in series:
            self._series[item.symbol.upper()] = item

    def __len__(self) -> int:
        return len(self._series)

    def symbols(self) -> list[str]:
        return sorted(self._series)

    def get(self, symbol: str | None) -> Series | None:
        if not symbol:
            return None
        return self._series.get(symbol.upper())

    @property
    def benchmark_series(self) -> Series | None:
        return self._series.get(self.benchmark)

    @property
    def has_benchmark(self) -> bool:
        return self.benchmark_series is not None and len(self.benchmark_series) > 1

    def add(self, series: Series) -> None:
        self._series[series.symbol.upper()] = series

    # -- loading -----------------------------------------------------------

    @classmethod
    def from_csv(cls, path: str | Path, benchmark: str = DEFAULT_BENCHMARK) -> "PriceStore":
        """Load a long-format price CSV.

        A missing file yields an empty store with a warning rather than raising:
        the backtest then reports that it could not run, which is a more useful
        outcome than a traceback.
        """
        import csv

        p = Path(path)
        if not p.exists():
            log.warning("Price file %s not found — the event study cannot run", p)
            return cls(benchmark=benchmark)

        rows: dict[str, list[tuple[date, float]]] = {}
        skipped = 0
        with p.open("r", encoding=ENCODING, newline="") as fh:
            for row in csv.DictReader(fh):
                day = _parse_date(_pick(row, "date"))
                symbol = _pick(row, "symbol")
                close = _parse_close(_pick(row, "close"))
                if day is None or symbol is None or close is None:
                    skipped += 1
                    continue
                rows.setdefault(str(symbol).strip().upper(), []).append((day, close))

        series: list[Series] = []
        for symbol, points in rows.items():
            points.sort(key=lambda pair: pair[0])
            # Deduplicate on date, keeping the last value for a repeated session.
            deduped: dict[date, float] = {}
            for day, close in points:
                deduped[day] = close
            ordered = sorted(deduped.items())
            series.append(
                Series(symbol=symbol, dates=[d for d, _ in ordered], closes=[c for _, c in ordered])
            )

        if skipped:
            log.warning("Skipped %d unusable price row(s) in %s", skipped, p)
        log.info("Loaded prices for %d symbols from %s", len(series), p)
        return cls(series, benchmark=benchmark)


def effective_event_day(disclosed_at: datetime | None) -> date | None:
    """The first session whose close could have reacted to the disclosure.

    A filing at or after 15:30 IST lands after the close, so the reaction shows
    up in the *next* session. Getting this wrong shifts the entire event window
    by a day and quietly destroys the study: the announcement-day return would
    be measured before the news was public.
    """
    if disclosed_at is None:
        return None
    from datetime import timedelta

    if disclosed_at.time() >= MARKET_CLOSE:
        return disclosed_at.date() + timedelta(days=1)
    return disclosed_at.date()
