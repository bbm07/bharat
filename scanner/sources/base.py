"""Source adapter contract.

Each adapter turns one upstream feed into ``list[Announcement]`` for a date
range, and reports *why* it returned what it did. The status is as much a part
of the result as the rows: an empty list with ``status=OK`` means the exchange
had nothing (holiday, quiet day), while ``status=FAILED`` means we do not know
what happened that day and must not present the gap as silence.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any

from ..models import Announcement

log = logging.getLogger(__name__)


class SourceStatus(str, Enum):
    OK = "ok"  # fetched successfully (may legitimately be zero rows)
    FAILED = "failed"  # transport/parse failure -- coverage unknown
    DISABLED = "disabled"  # switched off in config
    SKIPPED = "skipped"  # not applicable to this run


@dataclass(slots=True)
class SourceResult:
    source: str
    status: SourceStatus
    announcements: list[Announcement] = field(default_factory=list)
    error: str | None = None
    pages_fetched: int = 0
    # Rows the upstream returned but we could not normalise, kept for triage.
    unparsed: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status is SourceStatus.OK

    @property
    def count(self) -> int:
        return len(self.announcements)

    def summary(self) -> str:
        if self.status is SourceStatus.OK:
            extra = f", {len(self.unparsed)} unparsed" if self.unparsed else ""
            return f"{self.source}: ok, {self.count} announcements ({self.pages_fetched} pages{extra})"
        return f"{self.source}: {self.status.value} -- {self.error}"


class AnnouncementSource(ABC):
    """Base class for announcement feeds."""

    name: str = "unknown"
    reliability: float = 1.0

    @abstractmethod
    def fetch(self, from_date: date, to_date: date) -> SourceResult:
        """Fetch announcements in ``[from_date, to_date]`` inclusive.

        Implementations must not raise for upstream problems -- catch and return
        ``SourceStatus.FAILED`` so one dead source cannot abort the whole run.
        """
        raise NotImplementedError
