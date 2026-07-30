"""NSE corporate-announcement ingestion.

Endpoint: ``www.nseindia.com/api/corporate-announcements``

Two quirks drive the shape of this adapter:

1. **Cookie handshake.** The JSON endpoints return 401/403 to a cold session.
   NSE sets ``nsit``/``nseappid`` cookies when you load an ordinary HTML page,
   and the API only answers once those are present. The cookies also expire
   mid-run, so a single 401 triggers one re-handshake and retry rather than
   failing the pull.
2. **Range limits.** Long ranges are rejected or silently truncated, so the
   request is chunked into windows of ``max_range_days``.

NSE is fetched alongside BSE rather than instead of it: NSE carries the trading
symbol (which the watchlist and the price-based validation layer need) while BSE
carries the richer category/subcategory pair.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Iterator

import requests

from ..http_client import FetchError, build_session, get, get_json
from ..models import Announcement
from ..utils.dates import parse_exchange_datetime, to_nse_date
from .base import AnnouncementSource, SourceResult, SourceStatus

log = logging.getLogger(__name__)

API_URL = "https://www.nseindia.com/api/corporate-announcements"
BOOTSTRAP_URL = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
HOME_URL = "https://www.nseindia.com/"

API_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Referer": BOOTSTRAP_URL,
    "X-Requested-With": "XMLHttpRequest",
}

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "source_id": ("seq_id", "seqId", "SEQ_ID"),
    "symbol": ("symbol", "SYMBOL"),
    "company_name": ("sm_name", "companyName", "comp_name", "smName"),
    "isin": ("sm_isin", "isin", "ISIN"),
    # NSE's "desc" is the filing category; "bdp_descriptor" is its finer
    # descriptor. smIndustry is the company's *industry* and must not land in
    # subcategory -- Layer 2 tiers off these two fields.
    "category": ("desc", "bdp_descriptor", "subject"),
    "subcategory": ("bdp_descriptor", "sub_category"),
    "industry": ("smIndustry", "industry"),
    "headline": ("attchmntText", "desc", "subject"),
    "body": ("attchmntText", "details"),
    "disclosed_at": ("exchdisstime", "an_dt", "sort_date", "dt"),
    "attachment_url": ("attchmntFile", "attachmentFile"),
    "attachment_size": ("fileSize", "filesize"),
}


def _pick(row: dict[str, Any], field: str) -> Any:
    for key in FIELD_ALIASES.get(field, ()):
        if key in row:
            value = row[key]
            if value not in (None, "", "-", "NULL"):
                return value
    return None


def _to_int(value: Any) -> int | None:
    """NSE reports sizes as bare bytes or as strings like '235 KB'."""
    if value is None:
        return None
    text = str(value).strip().upper()
    multiplier = 1
    for suffix, mult in (("KB", 1024), ("MB", 1024 * 1024), ("B", 1)):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
            multiplier = mult
            break
    try:
        return int(float(text) * multiplier)
    except ValueError:
        return None


def _date_windows(from_date: date, to_date: date, size_days: int) -> Iterator[tuple[date, date]]:
    cursor = from_date
    step = timedelta(days=max(1, size_days) - 1)
    while cursor <= to_date:
        end = min(cursor + step, to_date)
        yield cursor, end
        cursor = end + timedelta(days=1)


class NSEAnnouncementSource(AnnouncementSource):
    """Pull NSE corporate announcements for a date range."""

    name = "NSE"
    reliability = 1.0  # primary exchange filing

    def __init__(
        self,
        session: requests.Session | None = None,
        *,
        timeout: float = 30.0,
        max_range_days: int = 30,
        index: str = "equities",
    ):
        self.session = session or build_session()
        self.timeout = timeout
        self.max_range_days = max_range_days
        self.index = index
        self._handshaken = False

    # -- session handshake -------------------------------------------------

    def _handshake(self, force: bool = False) -> None:
        """Load HTML pages so NSE issues the cookies its API requires."""
        if self._handshaken and not force:
            return
        if force:
            self.session.cookies.clear()
        for url in (HOME_URL, BOOTSTRAP_URL):
            get(
                self.session,
                url,
                source=self.name,
                headers={"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
                timeout=self.timeout,
            )
        self._handshaken = True
        log.debug("NSE handshake complete; cookies: %s", sorted(self.session.cookies.keys()))

    def _fetch_window(self, start: date, end: date) -> list[dict[str, Any]]:
        params = {
            "index": self.index,
            "from_date": to_nse_date(start),
            "to_date": to_nse_date(end),
        }
        self._handshake()
        try:
            payload = get_json(
                self.session, API_URL, source=self.name, params=params, headers=API_HEADERS, timeout=self.timeout
            )
        except FetchError as exc:
            # An expired cookie looks like an auth failure or an HTML body. One
            # forced re-handshake, then let the error stand.
            if exc.status in (401, 403) or "non-JSON" in str(exc):
                log.info("NSE rejected the request (%s); re-running handshake once", exc.status or "parse error")
                self._handshake(force=True)
                payload = get_json(
                    self.session, API_URL, source=self.name, params=params, headers=API_HEADERS, timeout=self.timeout
                )
            else:
                raise
        return self._extract_rows(payload)

    def fetch(self, from_date: date, to_date: date) -> SourceResult:
        result = SourceResult(source=self.name, status=SourceStatus.OK)
        seen: set[str] = set()

        try:
            for start, end in _date_windows(from_date, to_date, self.max_range_days):
                rows = self._fetch_window(start, end)
                result.pages_fetched += 1
                for row in rows:
                    ann = self._normalise(row, result)
                    if ann is None or ann.dedupe_key in seen:
                        continue
                    seen.add(ann.dedupe_key)
                    result.announcements.append(ann)
        except FetchError as exc:
            result.status = SourceStatus.FAILED
            result.error = str(exc)
            log.error("NSE fetch failed: %s", exc)
        except Exception as exc:
            result.status = SourceStatus.FAILED
            result.error = f"{type(exc).__name__}: {exc}"
            log.exception("NSE fetch raised unexpectedly")

        return result

    # -- parsing -----------------------------------------------------------

    @staticmethod
    def _extract_rows(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [r for r in payload if isinstance(r, dict)]
        if isinstance(payload, dict):
            for key in ("data", "rows", "records"):
                value = payload.get(key)
                if isinstance(value, list):
                    return [r for r in value if isinstance(r, dict)]
        return []

    def _normalise(self, row: dict[str, Any], result: SourceResult) -> Announcement | None:
        symbol = _pick(row, "symbol")
        headline = _pick(row, "headline")
        if symbol is None and headline is None:
            result.unparsed.append(row)
            return None

        source_id = _pick(row, "source_id")
        if source_id is None:
            # NSE omits seq_id on some rows; synthesise something stable from the
            # fields that do identify the filing so re-pulls stay idempotent.
            source_id = f"{symbol}-{_pick(row, 'disclosed_at')}-{str(headline)[:60]}"

        attachment_url = _pick(row, "attachment_url")

        return Announcement(
            source=self.name,
            source_id=str(source_id),
            source_reliability=self.reliability,
            company_name=str(_pick(row, "company_name") or symbol or ""),
            nse_symbol=str(symbol) if symbol else None,
            bse_scrip_code=None,
            isin=str(_pick(row, "isin") or "") or None,
            disclosed_at=parse_exchange_datetime(_pick(row, "disclosed_at")),
            category=str(_pick(row, "category") or ""),
            subcategory=str(_pick(row, "subcategory") or ""),
            industry=str(_pick(row, "industry") or "") or None,
            headline=str(headline or ""),
            body=str(_pick(row, "body") or ""),
            attachment_url=str(attachment_url) if attachment_url else None,
            attachment_size_bytes=_to_int(_pick(row, "attachment_size")),
            source_url=str(attachment_url) if attachment_url else BOOTSTRAP_URL,
            raw=row,
        )
