"""Normalised schema for Layer 1 (ingestion).

One record per disclosure, regardless of which exchange or feed produced it.
Downstream layers (classifier, scoring) consume only this schema -- they never
touch source-specific payload shapes.

Design notes
------------
* ``category`` / ``subcategory`` hold the *exchange's own* machine-readable
  codes verbatim. Layer 2 uses these as the first-pass tier signal, so they
  must survive normalisation without being cleaned up or title-cased.
* ``raw`` keeps the untouched source dict. When an exchange renames a field we
  can re-normalise historical pulls from disk instead of re-fetching.
* Times: ``disclosed_at`` is exchange-reported (IST, tz-aware). ``fetched_at``
  is our clock (UTC). Keeping both lets the validation layer measure
  disclosure-to-ingestion lag.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from typing import Any

# IST is a fixed +05:30 offset with no DST, so a fixed-offset tzinfo is used
# rather than zoneinfo -- Windows/Anaconda installs frequently lack the tzdata
# package and would otherwise raise ZoneInfoNotFoundError at import time.
IST = timezone(timedelta(hours=5, minutes=30), name="IST")

SCHEMA_VERSION = 1

_WS_RE = re.compile(r"\s+")


def _squash_ws(text: str | None) -> str:
    """Collapse whitespace. Exchange headlines arrive with stray \\r\\n and tabs."""
    if not text:
        return ""
    return _WS_RE.sub(" ", str(text)).strip()


@dataclass(slots=True)
class Announcement:
    """A single normalised disclosure."""

    # --- provenance -------------------------------------------------------
    source: str  # "BSE" | "NSE" | (later) "RSS:<feed>"
    source_id: str  # native id from the source (BSE NEWSID, NSE seq_id)
    source_reliability: float  # exchange filing > wire/PR > secondary news

    # --- identity ---------------------------------------------------------
    company_name: str
    nse_symbol: str | None = None
    bse_scrip_code: str | None = None
    isin: str | None = None
    # NSE reports the company's industry; BSE does not. Layer 6 needs a sector
    # to benchmark abnormal returns against, so it is captured at ingestion.
    industry: str | None = None

    # --- timing -----------------------------------------------------------
    disclosed_at: datetime | None = None  # exchange timestamp, tz-aware IST
    fetched_at: datetime | None = None  # our clock, UTC

    # --- exchange classification (Layer 2 first-pass signal) --------------
    category: str = ""
    subcategory: str = ""

    # --- content ----------------------------------------------------------
    headline: str = ""
    body: str = ""  # summary / attachment text where the source gives one
    attachment_url: str | None = None  # PDF, for Layer 2's second pass
    attachment_size_bytes: int | None = None
    source_url: str | None = None  # human-clickable link for the report

    # --- escape hatch -----------------------------------------------------
    raw: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        self.company_name = _squash_ws(self.company_name)
        self.headline = _squash_ws(self.headline)
        self.body = _squash_ws(self.body)
        self.category = _squash_ws(self.category)
        self.subcategory = _squash_ws(self.subcategory)
        if self.nse_symbol:
            self.nse_symbol = str(self.nse_symbol).strip().upper()
        if self.bse_scrip_code:
            self.bse_scrip_code = str(self.bse_scrip_code).strip()
        if self.isin:
            self.isin = str(self.isin).strip().upper()
        if self.fetched_at is None:
            self.fetched_at = datetime.now(timezone.utc)

    # -- keys --------------------------------------------------------------

    @property
    def dedupe_key(self) -> str:
        """Stable within-source identity. Re-pulling a day must not duplicate."""
        return hashlib.sha1(
            f"{self.source}|{self.source_id}".encode("utf-8")
        ).hexdigest()

    @property
    def content_fingerprint(self) -> str:
        """Best-effort cross-source identity: company + date + headline.

        Known limitation: this only matches when the two exchanges carry
        near-identical headline text. In practice BSE often prefixes its own
        boilerplate ("X has informed the Exchange that ..."), so real BSE/NSE
        pairs for the same filing frequently produce *different* fingerprints.
        Treat a match as a strong duplicate signal and a non-match as
        inconclusive -- reliable cross-exchange linking needs ISIN/symbol
        mapping plus fuzzy text comparison, which belongs downstream, not here.
        """
        day = self.disclosed_at.date().isoformat() if self.disclosed_at else ""
        ident = self.isin or self.nse_symbol or self.bse_scrip_code or self.company_name
        head = re.sub(r"[^a-z0-9 ]", "", self.headline.lower())[:120]
        return hashlib.sha1(f"{ident}|{day}|{head}".encode("utf-8")).hexdigest()

    # -- serialisation -----------------------------------------------------

    def to_dict(self, include_raw: bool = True) -> dict[str, Any]:
        out = asdict(self)
        out["disclosed_at"] = self.disclosed_at.isoformat() if self.disclosed_at else None
        out["fetched_at"] = self.fetched_at.isoformat() if self.fetched_at else None
        out["dedupe_key"] = self.dedupe_key
        out["content_fingerprint"] = self.content_fingerprint
        if not include_raw:
            out.pop("raw", None)
        return out

    @classmethod
    def field_names(cls) -> list[str]:
        return [f.name for f in fields(cls)]


# Column order for the flat CSV/DataFrame view. ``raw`` is excluded -- it is
# nested and only useful in the JSON view.
FLAT_COLUMNS: list[str] = [
    "disclosed_at",
    "source",
    "nse_symbol",
    "bse_scrip_code",
    "company_name",
    "industry",
    "category",
    "subcategory",
    "headline",
    "attachment_url",
    "source_url",
    "isin",
    "source_id",
    "source_reliability",
    "fetched_at",
    "dedupe_key",
    "content_fingerprint",
    "schema_version",
]
