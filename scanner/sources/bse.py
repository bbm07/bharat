"""BSE corporate-announcement ingestion.

Endpoint: ``api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w``

Why BSE first: its payload carries ``CATEGORYNAME`` / ``SUBCATNAME`` -- the
exchange's own classification of the filing. That pair is the single most useful
free signal we get, and Layer 2 keys its first-pass tiering off it, so the
adapter preserves both verbatim.

Response shape::

    {"Table":  [ {...one row per announcement...} ],
     "Table1": [ {"ROWCNT": 412} ]}

Field names are read through an alias table rather than hard-coded lookups --
BSE has renamed fields before, and a rename should degrade one column, not
break the pull.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import requests

from ..http_client import FetchError, build_session, get_json
from ..models import Announcement
from ..utils.dates import parse_exchange_datetime, to_bse_date
from .base import AnnouncementSource, SourceResult, SourceStatus

log = logging.getLogger(__name__)

API_URL = "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"
ATTACHMENT_BASE = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/"
ANNOUNCEMENT_PAGE = "https://www.bseindia.com/corporates/ann.html"

# BSE's API refuses requests without a bse browser Origin/Referer.
API_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.bseindia.com/",
    "Origin": "https://www.bseindia.com",
}

# normalised field -> candidate payload keys, in order of preference
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "source_id": ("NEWSID", "NEWS_ID", "SEQ_ID"),
    "scrip_code": ("SCRIP_CD", "SCRIP_CODE", "SCRIPCD"),
    "company_name": ("SLONGNAME", "COMPANYNAME", "COMPANY_NAME", "LONGNAME"),
    "headline": ("HEADLINE", "NEWSSUB", "SUBJECT"),
    "body": ("MORE", "NEWSBODY", "DETAILS"),
    "category": ("CATEGORYNAME", "CATEGORY", "NEWS_CATEGORY"),
    "subcategory": ("SUBCATNAME", "SUBCATEGORYNAME", "SUB_CATEGORY"),
    "disclosed_at": ("DT_TM", "NEWS_DT", "News_submission_dt", "DissemDT", "DT_TM2"),
    "attachment_name": ("ATTACHMENTNAME", "ATTACHMENT_NAME"),
    "attachment_size": ("Fld_Attachsize", "FLD_ATTACHSIZE", "ATTACHSIZE"),
    "external_url": ("NSURL", "URL"),
}


def _pick(row: dict[str, Any], field: str) -> Any:
    """First non-empty value among the aliases for ``field``."""
    for key in FIELD_ALIASES.get(field, ()):
        if key in row:
            value = row[key]
            if value not in (None, "", "NULL"):
                return value
    return None


def _to_int(value: Any) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


class BSEAnnouncementSource(AnnouncementSource):
    """Pull BSE corporate announcements for a date range."""

    name = "BSE"
    reliability = 1.0  # primary exchange filing

    def __init__(
        self,
        session: requests.Session | None = None,
        *,
        timeout: float = 30.0,
        max_pages: int = 50,
        page_size_hint: int = 50,
        scrip_code: str = "",
    ):
        self.session = session or build_session()
        self.timeout = timeout
        self.max_pages = max_pages
        self.page_size_hint = page_size_hint
        self.scrip_code = scrip_code  # "" = whole market

    # -- fetching ----------------------------------------------------------

    def _params(self, from_date: date, to_date: date, page: int) -> dict[str, Any]:
        return {
            "pageno": page,
            "strCat": "-1",  # all categories
            "strPrevDate": to_bse_date(from_date),
            "strToDate": to_bse_date(to_date),
            "strScrip": self.scrip_code,
            "strSearch": "P",
            "strType": "C",  # corporate announcements
            "subcategory": "-1",
        }

    def fetch(self, from_date: date, to_date: date) -> SourceResult:
        result = SourceResult(source=self.name, status=SourceStatus.OK)
        seen: set[str] = set()

        try:
            for page in range(1, self.max_pages + 1):
                payload = get_json(
                    self.session,
                    API_URL,
                    source=self.name,
                    params=self._params(from_date, to_date, page),
                    headers=API_HEADERS,
                    timeout=self.timeout,
                )
                rows = self._extract_rows(payload)
                result.pages_fetched = page

                if not rows:
                    break

                new_on_page = 0
                for row in rows:
                    ann = self._normalise(row, result)
                    if ann is None:
                        continue
                    if ann.dedupe_key in seen:
                        continue
                    seen.add(ann.dedupe_key)
                    result.announcements.append(ann)
                    new_on_page += 1

                total = self._total_rowcount(payload)
                if total is not None and len(seen) >= total:
                    break
                if new_on_page == 0:
                    # Same page echoed back -- BSE does this instead of returning
                    # an empty page past the end. Stop rather than loop to max.
                    log.debug("BSE page %d added no new rows; stopping pagination", page)
                    break
                if len(rows) < self.page_size_hint:
                    break
            else:
                log.warning(
                    "BSE pagination hit max_pages=%d; results may be truncated for %s..%s",
                    self.max_pages,
                    from_date,
                    to_date,
                )
        except FetchError as exc:
            # Partial pages already collected are still returned, but the status
            # marks the range as incomplete so no caller reads it as a quiet day.
            result.status = SourceStatus.FAILED
            result.error = str(exc)
            log.error("BSE fetch failed: %s", exc)
        except Exception as exc:  # defensive: a dead source must not kill the run
            result.status = SourceStatus.FAILED
            result.error = f"{type(exc).__name__}: {exc}"
            log.exception("BSE fetch raised unexpectedly")

        return result

    # -- parsing -----------------------------------------------------------

    @staticmethod
    def _extract_rows(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, dict):
            for key in ("Table", "table", "Data", "data"):
                value = payload.get(key)
                if isinstance(value, list):
                    return [r for r in value if isinstance(r, dict)]
            return []
        if isinstance(payload, list):
            return [r for r in payload if isinstance(r, dict)]
        return []

    @staticmethod
    def _total_rowcount(payload: Any) -> int | None:
        if not isinstance(payload, dict):
            return None
        table1 = payload.get("Table1")
        if isinstance(table1, list) and table1 and isinstance(table1[0], dict):
            for key in ("ROWCNT", "RowCnt", "rowcnt", "TotalRows"):
                count = _to_int(table1[0].get(key))
                if count is not None:
                    return count
        return None

    def _normalise(self, row: dict[str, Any], result: SourceResult) -> Announcement | None:
        source_id = _pick(row, "source_id")
        headline = _pick(row, "headline")
        if source_id is None and headline is None:
            # Nothing to key on and nothing to read -- keep it for triage.
            result.unparsed.append(row)
            return None

        scrip = _pick(row, "scrip_code")
        attachment_name = _pick(row, "attachment_name")
        attachment_url = f"{ATTACHMENT_BASE}{attachment_name}" if attachment_name else None
        external = _pick(row, "external_url")

        return Announcement(
            source=self.name,
            source_id=str(source_id) if source_id is not None else f"bse-nohash-{hash(headline) & 0xFFFFFFFF:08x}",
            source_reliability=self.reliability,
            company_name=str(_pick(row, "company_name") or ""),
            bse_scrip_code=str(scrip) if scrip is not None else None,
            nse_symbol=None,  # BSE payload carries no NSE symbol; joined later
            disclosed_at=parse_exchange_datetime(_pick(row, "disclosed_at")),
            category=str(_pick(row, "category") or ""),
            subcategory=str(_pick(row, "subcategory") or ""),
            headline=str(headline or ""),
            body=str(_pick(row, "body") or ""),
            attachment_url=attachment_url,
            attachment_size_bytes=_to_int(_pick(row, "attachment_size")),
            source_url=str(external) if external else (attachment_url or ANNOUNCEMENT_PAGE),
            raw=row,
        )
