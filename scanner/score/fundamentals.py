"""Company fundamentals, loaded from a Screener.in export.

Layer 3 needs a denominator: an order worth ₹500 crore is transformative for a
₹800-crore-revenue company and a rounding error for Reliance. That denominator
comes from a Screener export rather than a live API, because Screener's export
is the pipeline the user already maintains.

The rule this module exists to enforce, and the direct analogue of Layer 1's
"a fetch failure is never no-events":

    **Missing fundamentals are not a magnitude of 1.0.**

If we do not know the revenue, we do not know whether the order matters. Scoring
must say so -- :class:`Fundamentals.is_sufficient_for` reports what can actually
be computed, and the engine drops confidence and labels the basis rather than
quietly assuming a neutral multiplier and emitting a confident-looking number.

All monetary fields are in **INR crore**, matching :mod:`scanner.score.amounts`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Iterable

from ..utils.io import ENCODING

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Fundamentals:
    """What we know about one company. Every field is optional by design."""

    symbol: str
    company_name: str | None = None
    isin: str | None = None
    bse_scrip_code: str | None = None

    market_cap: float | None = None  # crore
    annual_revenue: float | None = None  # crore, trailing twelve months
    ebitda: float | None = None  # crore
    ebitda_margin: float | None = None  # percent
    pat: float | None = None  # crore
    cfo: float | None = None  # crore -- cash from operations
    net_debt: float | None = None  # crore
    equity_shares: float | None = None  # crore of shares outstanding
    promoter_holding: float | None = None  # percent
    pledged_percent: float | None = None  # percent of promoter holding
    order_book: float | None = None  # crore, where the stock is tracked that way

    @property
    def cfo_to_ebitda(self) -> float | None:
        """The primary earnings-quality discriminator.

        Well below 1.0 over time means reported profit is not converting to cash.
        """
        if self.cfo is None or not self.ebitda:
            return None
        return self.cfo / self.ebitda

    @property
    def book_to_bill(self) -> float | None:
        if self.order_book is None or not self.annual_revenue:
            return None
        return self.order_book / self.annual_revenue

    def is_sufficient_for(self, basis: str) -> bool:
        """Whether the denominator for a given magnitude basis is present."""
        return {
            "revenue": self.annual_revenue is not None and self.annual_revenue > 0,
            "market_cap": self.market_cap is not None and self.market_cap > 0,
            "order_book": self.order_book is not None and self.order_book > 0,
            "ebitda": self.ebitda is not None and self.ebitda != 0,
            "equity": self.market_cap is not None and self.market_cap > 0,
        }.get(basis, False)

    @property
    def known_field_count(self) -> int:
        return sum(
            1
            for f in fields(self)
            if f.name not in {"symbol", "company_name", "isin", "bse_scrip_code"}
            and getattr(self, f.name) is not None
        )


# Screener exports (and hand-maintained sheets) use varied headers. Map them all
# onto the dataclass rather than demanding one exact spelling.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "symbol": ("symbol", "nse_symbol", "nse code", "nse_code", "ticker"),
    "company_name": ("company_name", "name", "company", "company name"),
    "isin": ("isin",),
    "bse_scrip_code": ("bse_scrip_code", "bse code", "bse_code", "scrip_code", "scrip code"),
    "market_cap": ("market_cap", "market capitalization", "market capitalisation", "mcap", "market cap"),
    "annual_revenue": ("annual_revenue", "sales", "revenue", "total revenue", "sales ttm", "revenue ttm"),
    "ebitda": ("ebitda", "operating profit", "ebitda ttm"),
    "ebitda_margin": ("ebitda_margin", "opm", "operating profit margin", "ebitda margin"),
    "pat": ("pat", "net profit", "profit after tax", "net_profit"),
    "cfo": ("cfo", "cash from operations", "operating cash flow", "cash_from_operations"),
    "net_debt": ("net_debt", "net debt", "borrowings", "debt"),
    "equity_shares": ("equity_shares", "shares outstanding", "no_of_shares", "share capital"),
    "promoter_holding": ("promoter_holding", "promoter holding", "promoters holding"),
    "pledged_percent": ("pledged_percent", "pledged percentage", "promoter pledge", "pledged"),
    "order_book": ("order_book", "order book", "orderbook"),
}

_NUMERIC_FIELDS = {
    f.name for f in fields(Fundamentals)
} - {"symbol", "company_name", "isin", "bse_scrip_code"}


def _clean_number(value: Any) -> float | None:
    """Parse a spreadsheet cell into a float.

    Screener exports carry ₹, commas, percent signs and stray footnote markers;
    blanks and dashes mean "not reported", which must stay ``None`` rather than
    collapsing to 0.0. A revenue of zero and an unknown revenue are different
    facts, and only one of them is a valid denominator.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text in {"-", "--", "NA", "N/A", "na", "nan", "None", ""}:
        return None
    for ch in ("₹", ",", "%", "Rs.", "Rs", "INR", "*"):
        text = text.replace(ch, "")
    text = text.strip()
    if text.startswith("(") and text.endswith(")"):  # accounting negatives
        text = "-" + text[1:-1]
    try:
        return float(text)
    except ValueError:
        log.debug("Unparseable numeric cell: %r", value)
        return None


def from_row(row: dict[str, Any]) -> Fundamentals | None:
    """Build a :class:`Fundamentals` from one export row, or ``None`` if unkeyed."""
    lowered = {str(k).strip().lower(): v for k, v in row.items()}

    def pick(field: str) -> Any:
        for alias in COLUMN_ALIASES.get(field, ()):
            if alias in lowered and str(lowered[alias]).strip() not in ("", "-"):
                return lowered[alias]
        return None

    symbol = pick("symbol")
    if symbol is None:
        return None

    kwargs: dict[str, Any] = {"symbol": str(symbol).strip().upper()}
    for field in ("company_name", "isin", "bse_scrip_code"):
        raw = pick(field)
        if raw is not None:
            kwargs[field] = str(raw).strip()
    if "isin" in kwargs:
        kwargs["isin"] = kwargs["isin"].upper()
    for field in sorted(_NUMERIC_FIELDS):
        kwargs[field] = _clean_number(pick(field))
    return Fundamentals(**kwargs)


class FundamentalsStore:
    """Lookup by NSE symbol, ISIN or BSE scrip code.

    Multiple keys matter because BSE rows carry a scrip code and no symbol,
    while NSE rows carry a symbol and an ISIN -- the same company reaches Layer 3
    identified two different ways depending on which exchange filed it.
    """

    def __init__(self, records: Iterable[Fundamentals] = ()):
        self._by_symbol: dict[str, Fundamentals] = {}
        self._by_isin: dict[str, Fundamentals] = {}
        self._by_scrip: dict[str, Fundamentals] = {}
        for record in records:
            self.add(record)

    def add(self, record: Fundamentals) -> None:
        if record.symbol:
            self._by_symbol[record.symbol.upper()] = record
        if record.isin:
            self._by_isin[record.isin.upper()] = record
        if record.bse_scrip_code:
            self._by_scrip[str(record.bse_scrip_code).strip()] = record

    def __len__(self) -> int:
        return len(self._by_symbol)

    def get(
        self,
        symbol: str | None = None,
        isin: str | None = None,
        bse_scrip_code: str | None = None,
    ) -> Fundamentals | None:
        """Most reliable key first: ISIN, then symbol, then scrip code."""
        if isin and (hit := self._by_isin.get(isin.upper())):
            return hit
        if symbol and (hit := self._by_symbol.get(symbol.upper())):
            return hit
        if bse_scrip_code and (hit := self._by_scrip.get(str(bse_scrip_code).strip())):
            return hit
        return None

    def for_announcement(self, announcement: Any) -> Fundamentals | None:
        return self.get(
            symbol=getattr(announcement, "nse_symbol", None),
            isin=getattr(announcement, "isin", None),
            bse_scrip_code=getattr(announcement, "bse_scrip_code", None),
        )

    # -- loading -----------------------------------------------------------

    @classmethod
    def from_csv(cls, path: str | Path) -> "FundamentalsStore":
        """Load a Screener-style CSV export.

        A missing file yields an **empty** store with a warning, not an
        exception: the pipeline must still run and report every magnitude as
        unknown rather than refusing to produce a feed at all.
        """
        import csv

        p = Path(path)
        if not p.exists():
            log.warning(
                "Fundamentals file %s not found -- every magnitude will be reported as unknown", p
            )
            return cls()

        records: list[Fundamentals] = []
        skipped = 0
        with p.open("r", encoding=ENCODING, newline="") as fh:
            for row in csv.DictReader(fh):
                record = from_row(row)
                if record is None:
                    skipped += 1
                    continue
                records.append(record)
        if skipped:
            log.warning("Skipped %d fundamentals row(s) with no usable symbol column", skipped)
        log.info("Loaded fundamentals for %d companies from %s", len(records), p)
        return cls(records)
