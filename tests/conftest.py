"""Shared test fixtures.

The adapters are exercised against a fake ``requests.Session`` that replays
recorded exchange payloads. No test touches the network, so the suite runs
offline and in CI.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name: str) -> Any:
    with (FIXTURE_DIR / name).open("r", encoding="utf-8") as fh:
        return json.load(fh)


class FakeResponse:
    def __init__(self, payload: Any = None, status_code: int = 200, text: str | None = None):
        self.status_code = status_code
        if text is not None:
            self.text = text
        else:
            self.text = json.dumps(payload) if payload is not None else ""
        self._payload = payload

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("No JSON object could be decoded")
        return self._payload


class FakeSession:
    """Replays canned responses and records every request made.

    ``handler`` receives ``(url, params)`` and returns a FakeResponse or raises.
    """

    def __init__(self, handler: Callable[[str, dict[str, Any] | None], FakeResponse]):
        self.handler = handler
        self.headers: dict[str, str] = {}
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self.cookies = _FakeCookieJar()

    def get(self, url: str, params: dict[str, Any] | None = None, headers=None, timeout=None) -> FakeResponse:
        self.calls.append((url, params))
        return self.handler(url, params)


class _FakeCookieJar(dict):
    def clear(self) -> None:  # type: ignore[override]
        super().clear()

    def keys(self):  # type: ignore[override]
        return super().keys()


@pytest.fixture(autouse=True)
def no_backoff_sleep(monkeypatch) -> list[float]:
    """Neutralise retry backoff.

    The retry paths are exercised on purpose, so without this the suite spends
    most of its wall clock in ``time.sleep``. Recorded delays are returned so a
    test can assert that backoff *was* applied.
    """
    delays: list[float] = []
    monkeypatch.setattr("scanner.http_client.time.sleep", lambda s: delays.append(s))
    return delays


@pytest.fixture
def bse_pages() -> list[Any]:
    return [
        load_fixture("bse_announcements_page1.json"),
        load_fixture("bse_announcements_page2.json"),
    ]


@pytest.fixture
def nse_rows() -> Any:
    return load_fixture("nse_announcements.json")
