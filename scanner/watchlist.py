"""Layer 4: watchlist matching.

The trap this module exists to avoid: a watchlist of NSE symbols cannot be
matched against BSE rows by symbol, because **BSE announcements carry a scrip
code and no symbol at all**. Naive ``ann.nse_symbol in watchlist`` silently drops
every BSE filing for a watchlisted company -- and BSE is where the richer
category codes come from, so those are exactly the rows worth keeping.

Matching therefore works on three keys (symbol, ISIN, scrip code) and can use the
fundamentals store as a cross-reference: the Screener export already maps all
three onto one company, so a watchlist entry of "RELIANCE" matches a BSE row
identified only as scrip 500325.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

log = logging.getLogger(__name__)

_ISIN_RE = re.compile(r"^IN[A-Z0-9]{10}$")
_SCRIP_RE = re.compile(r"^\d{6}$")


@dataclass(slots=True)
class Watchlist:
    """A set of companies to follow, keyed however the user wrote them.

    Entries are classified by shape: ``INE002A01018`` is an ISIN, ``500325`` is a
    BSE scrip code, anything else is treated as an NSE symbol.
    """

    symbols: set[str] = field(default_factory=set)
    isins: set[str] = field(default_factory=set)
    scrip_codes: set[str] = field(default_factory=set)

    @classmethod
    def from_entries(cls, entries: Iterable[str]) -> "Watchlist":
        watchlist = cls()
        for raw in entries:
            entry = str(raw).strip().upper()
            if not entry:
                continue
            if _ISIN_RE.match(entry):
                watchlist.isins.add(entry)
            elif _SCRIP_RE.match(entry):
                watchlist.scrip_codes.add(entry)
            else:
                watchlist.symbols.add(entry)
        return watchlist

    @property
    def is_empty(self) -> bool:
        return not (self.symbols or self.isins or self.scrip_codes)

    def __len__(self) -> int:
        return len(self.symbols) + len(self.isins) + len(self.scrip_codes)

    # -- matching ----------------------------------------------------------

    def matches(self, announcement: Any, store: Any | None = None) -> bool:
        """Whether this announcement belongs to a watchlisted company.

        ``store`` is an optional :class:`~scanner.score.fundamentals.FundamentalsStore`
        used to resolve identifiers the announcement itself does not carry. Without
        it, a BSE row can only match by scrip code or ISIN.
        """
        symbol = (getattr(announcement, "nse_symbol", None) or "").upper()
        isin = (getattr(announcement, "isin", None) or "").upper()
        scrip = str(getattr(announcement, "bse_scrip_code", None) or "").strip()

        if symbol and symbol in self.symbols:
            return True
        if isin and isin in self.isins:
            return True
        if scrip and scrip in self.scrip_codes:
            return True

        # Cross-reference: the record knows all three keys even when the
        # announcement carries only one.
        if store is not None:
            record = store.get(symbol=symbol or None, isin=isin or None, bse_scrip_code=scrip or None)
            if record is not None:
                if (record.symbol or "").upper() in self.symbols:
                    return True
                if record.isin and record.isin.upper() in self.isins:
                    return True
                if record.bse_scrip_code and str(record.bse_scrip_code).strip() in self.scrip_codes:
                    return True
        return False

    def unresolved_entries(self, store: Any | None) -> list[str]:
        """Watchlist symbols the fundamentals store has never heard of.

        Worth surfacing: a typo'd or delisted ticker silently matches nothing,
        and the user would otherwise just see an empty watchlist section.
        """
        if store is None:
            return []
        missing = [s for s in sorted(self.symbols) if store.get(symbol=s) is None]
        missing += [i for i in sorted(self.isins) if store.get(isin=i) is None]
        missing += [c for c in sorted(self.scrip_codes) if store.get(bse_scrip_code=c) is None]
        return missing


@dataclass(slots=True)
class SplitFeed:
    """A ranked feed divided into watchlist and market-wide sections."""

    watchlist: list[Any] = field(default_factory=list)
    market_wide: list[Any] = field(default_factory=list)
    #: Rows Layer 2 or 3 flagged for a human look, regardless of section.
    needs_review: list[Any] = field(default_factory=list)
    #: Tier C / unjudged rows, kept for counting but never ranked.
    suppressed: list[Any] = field(default_factory=list)

    @property
    def total_ranked(self) -> int:
        return len(self.watchlist) + len(self.market_wide)

    def counts(self) -> dict[str, int]:
        return {
            "watchlist": len(self.watchlist),
            "market_wide": len(self.market_wide),
            "needs_review": len(self.needs_review),
            "suppressed": len(self.suppressed),
        }


def split_feed(
    scored: Sequence[Any],
    watchlist: Watchlist,
    store: Any | None = None,
) -> SplitFeed:
    """Rank the scored feed and split it into watchlist / market-wide.

    Ranking is by ``|score|`` descending, so direction does not affect position --
    a -70 outranks a +40. Tier C and unjudged rows never enter either section;
    they are counted in ``suppressed`` so the report can state what it dropped
    rather than quietly shrinking.
    """
    from .score.engine import rank  # local import: Layer 4 does not depend on scoring's API

    feed = SplitFeed()
    for item in scored:
        if item.score.abs_value == 0:
            feed.suppressed.append(item)
        if getattr(item.classification, "needs_review", False):
            feed.needs_review.append(item)

    for item in rank(scored):
        if watchlist.matches(item.announcement, store):
            feed.watchlist.append(item)
        else:
            feed.market_wide.append(item)
    return feed
