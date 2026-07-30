"""HTTP plumbing shared by the source adapters.

Two things matter here beyond convenience:

1. Both exchanges reject requests that do not look like a browser. NSE in
   particular requires a cookie handshake against an HTML page before its JSON
   endpoints answer, and the cookies expire mid-session.
2. A transport failure must stay distinguishable from an empty result. The
   adapters therefore raise :class:`FetchError` instead of returning ``[]`` so
   the orchestrator can never record a network problem as "no announcements
   today".
"""

from __future__ import annotations

import logging
import random
import time
from typing import Any

import requests

log = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Retry only on these. A 403/404 is an answer, not a hiccup -- retrying it just
# burns time and makes us look like a scraper.
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class FetchError(RuntimeError):
    """A source could not be read. Never means 'there was nothing to read'."""

    def __init__(self, source: str, message: str, status: int | None = None):
        super().__init__(f"[{source}] {message}")
        self.source = source
        self.status = status


def build_session(
    user_agent: str = DEFAULT_USER_AGENT,
    extra_headers: dict[str, str] | None = None,
) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
        }
    )
    if extra_headers:
        session.headers.update(extra_headers)
    return session


def get(
    session: requests.Session,
    url: str,
    *,
    source: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
    max_retries: int = 3,
    backoff_base: float = 1.5,
) -> requests.Response:
    """GET with bounded exponential backoff on transient failures only."""
    last_error: str = "no attempt made"
    last_status: int | None = None

    for attempt in range(1, max_retries + 1):
        try:
            resp = session.get(url, params=params, headers=headers, timeout=timeout)
        except requests.exceptions.ProxyError as exc:
            # A proxy refusing the CONNECT tunnel is a policy decision (common on
            # corporate networks that blocklist exchange hosts). It will refuse
            # the next two attempts identically, so fail fast and say why.
            raise FetchError(
                source,
                f"GET {url} blocked by the local HTTP proxy -- this is an egress-policy "
                f"denial, not a transient error: {exc}",
            ) from exc
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            log.warning("%s GET %s attempt %d/%d failed: %s", source, url, attempt, max_retries, last_error)
        else:
            if resp.status_code in RETRY_STATUS:
                last_status = resp.status_code
                last_error = f"HTTP {resp.status_code}"
                log.warning(
                    "%s GET %s attempt %d/%d returned %d", source, url, attempt, max_retries, resp.status_code
                )
            else:
                return resp

        if attempt < max_retries:
            # jitter so parallel source pulls do not synchronise their retries
            delay = backoff_base ** attempt + random.uniform(0, 0.4)
            time.sleep(delay)

    raise FetchError(source, f"GET {url} failed after {max_retries} attempts: {last_error}", last_status)


def get_json(session: requests.Session, url: str, *, source: str, **kwargs: Any) -> Any:
    """GET and parse JSON, with the body echoed into the error on a parse failure.

    Both exchanges answer with an HTML error page or an empty body under load;
    without the snippet a bare JSONDecodeError is impossible to diagnose.
    """
    resp = get(session, url, source=source, **kwargs)
    if resp.status_code != 200:
        raise FetchError(source, f"GET {url} returned HTTP {resp.status_code}", resp.status_code)
    if not resp.text.strip():
        raise FetchError(source, f"GET {url} returned an empty body", resp.status_code)
    try:
        return resp.json()
    except ValueError as exc:
        snippet = resp.text[:200].replace("\n", " ")
        raise FetchError(source, f"GET {url} returned non-JSON ({exc}): {snippet!r}", resp.status_code) from exc
