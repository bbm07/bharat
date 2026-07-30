"""Configuration loading.

Everything tunable lives in ``config/config.yaml`` -- watchlist, source toggles,
timeouts, output paths. Code reads config; it never hard-codes a watchlist or a
threshold.

Only the Layer 1 keys are consumed today. Unknown keys are preserved on
:attr:`Config.extra` so that config written for later layers (tier weights, the
LLM flag) round-trips without this loader needing to know about it yet.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .utils.io import ENCODING

log = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "config.yaml"

_KNOWN_KEYS = {"sources", "ingestion", "output", "watchlist", "logging", "scoring", "backtest"}


@dataclass(slots=True)
class SourceConfig:
    enabled: bool = True
    timeout_seconds: float = 30.0
    max_retries: int = 3
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Config:
    sources: dict[str, SourceConfig] = field(default_factory=dict)
    ingestion: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] = field(default_factory=dict)
    scoring: dict[str, Any] = field(default_factory=dict)
    backtest: dict[str, Any] = field(default_factory=dict)
    watchlist: list[str] = field(default_factory=list)
    logging_level: str = "INFO"
    extra: dict[str, Any] = field(default_factory=dict)
    path: Path | None = None

    # -- accessors ---------------------------------------------------------

    def source(self, name: str) -> SourceConfig:
        """Config for a source, defaulting to enabled if unlisted."""
        return self.sources.get(name.lower(), SourceConfig())

    def is_enabled(self, name: str) -> bool:
        return self.source(name).enabled

    @property
    def output_dir(self) -> Path:
        return Path(self.output.get("directory", "data/raw"))

    @property
    def fundamentals_csv(self) -> Path | None:
        """Path to the Screener export, if one is configured."""
        raw = self.scoring.get("fundamentals_csv")
        return Path(raw) if raw else None

    @property
    def prices_csv(self) -> Path | None:
        """Path to the daily price history for Layer 6, if configured."""
        raw = self.backtest.get("prices_csv")
        return Path(raw) if raw else None

    @property
    def backtest_window(self) -> tuple[int, int]:
        window = self.backtest.get("window") or [-1, 5]
        return int(window[0]), int(window[1])

    @property
    def watchlist_symbols(self) -> set[str]:
        return {str(s).strip().upper() for s in self.watchlist if str(s).strip()}

    # -- loading -----------------------------------------------------------

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Config":
        cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
        if not cfg_path.exists():
            log.warning("Config file %s not found; falling back to defaults", cfg_path)
            return cls(path=cfg_path)

        with cfg_path.open("r", encoding=ENCODING) as fh:
            data = yaml.safe_load(fh) or {}
        if not isinstance(data, dict):
            raise ValueError(f"Config root must be a mapping, got {type(data).__name__} in {cfg_path}")

        sources: dict[str, SourceConfig] = {}
        for name, raw in (data.get("sources") or {}).items():
            raw = raw or {}
            if not isinstance(raw, dict):
                raise ValueError(f"sources.{name} must be a mapping in {cfg_path}")
            known = {"enabled", "timeout_seconds", "max_retries"}
            sources[str(name).lower()] = SourceConfig(
                enabled=bool(raw.get("enabled", True)),
                timeout_seconds=float(raw.get("timeout_seconds", 30.0)),
                max_retries=int(raw.get("max_retries", 3)),
                options={k: v for k, v in raw.items() if k not in known},
            )

        return cls(
            sources=sources,
            ingestion=dict(data.get("ingestion") or {}),
            output=dict(data.get("output") or {}),
            scoring=dict(data.get("scoring") or {}),
            backtest=dict(data.get("backtest") or {}),
            watchlist=list(data.get("watchlist") or []),
            logging_level=str((data.get("logging") or {}).get("level", "INFO")).upper(),
            extra={k: v for k, v in data.items() if k not in _KNOWN_KEYS},
            path=cfg_path,
        )
