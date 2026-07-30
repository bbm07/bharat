"""Date/time parsing for exchange payloads.

The exchanges are not consistent about timestamp format -- the same BSE field
has been seen as ``2026-07-29T15:32:11.000``, ``29 Jul 2026 15:32:11`` and
``29-07-2026 15:32``. Rather than pin one format and crash on the others, try a
list and fall back to ``None`` (the row still normalises, just without a
timestamp, and Layer 1 flags it).
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from ..models import IST

log = logging.getLogger(__name__)

_FORMATS = (
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y",
    "%d %b %Y %H:%M:%S",
    "%d %b %Y %H:%M",
    "%d %b %Y",
    "%d-%b-%Y %H:%M:%S",
    "%d-%b-%Y %H:%M",
    "%d-%b-%Y",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y",
)


def parse_exchange_datetime(value: object) -> datetime | None:
    """Parse an exchange timestamp into a tz-aware IST datetime.

    Naive inputs are assumed IST, which is correct for both BSE and NSE -- they
    report in local exchange time.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=IST)
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "-", "nan"}:
        return None
    # Trailing "Z" or an explicit offset -- let fromisoformat handle it first.
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)
    except ValueError:
        pass
    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    log.debug("Unparseable exchange timestamp: %r", text)
    return None


def to_bse_date(d: date) -> str:
    """BSE announcement API wants YYYYMMDD."""
    return d.strftime("%Y%m%d")


def to_nse_date(d: date) -> str:
    """NSE announcement API wants DD-MM-YYYY."""
    return d.strftime("%d-%m-%Y")
