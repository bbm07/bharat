from __future__ import annotations

import json
from datetime import date, datetime, timezone

import pytest

from scanner.config import Config, SourceConfig
from scanner.ingest import IngestRun, build_sources, dedupe, persist, run_ingestion, to_dataframe
from scanner.models import FLAT_COLUMNS, IST, Announcement
from scanner.sources.base import AnnouncementSource, SourceResult, SourceStatus

DAY = date(2026, 7, 29)


class StubSource(AnnouncementSource):
    def __init__(self, name, announcements=(), status=SourceStatus.OK, error=None):
        self.name = name
        self._result = SourceResult(
            source=name, status=status, announcements=list(announcements), error=error, pages_fetched=1
        )

    def fetch(self, from_date, to_date):
        return self._result


def ann(source="BSE", sid="1", symbol="RELIANCE", when=None, headline="Order win") -> Announcement:
    return Announcement(
        source=source,
        source_id=sid,
        source_reliability=1.0,
        company_name="Reliance Industries Ltd",
        nse_symbol=symbol,
        headline=headline,
        disclosed_at=when or datetime(2026, 7, 29, 15, 42, tzinfo=IST),
    )


# -- merging ---------------------------------------------------------------


def test_merges_sources_and_sorts_newest_first():
    early = ann(sid="a", when=datetime(2026, 7, 29, 9, 0, tzinfo=IST))
    late = ann(source="NSE", sid="b", when=datetime(2026, 7, 29, 18, 0, tzinfo=IST))
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", [early]), StubSource("NSE", [late])])
    assert [a.source_id for a in run.announcements] == ["b", "a"]
    assert run.counts_by_source == {"BSE": 1, "NSE": 1}


def test_rows_without_a_timestamp_sort_last_and_are_kept():
    timed = ann(sid="a")
    untimed = ann(sid="b", when=None)
    untimed.disclosed_at = None
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", [untimed, timed])])
    assert [a.source_id for a in run.announcements] == ["a", "b"]


def test_dedupe_drops_same_source_repeats_but_keeps_cross_source_pairs():
    a1, a2 = ann(source="BSE", sid="x"), ann(source="BSE", sid="x")
    b = ann(source="NSE", sid="x")
    out = dedupe([a1, a2, b])
    assert len(out) == 2
    assert {o.source for o in out} == {"BSE", "NSE"}


def test_rejects_inverted_range():
    with pytest.raises(ValueError):
        run_ingestion(Config(), date(2026, 7, 30), DAY, sources=[StubSource("BSE")])


# -- the completeness invariant -------------------------------------------


def test_run_is_complete_when_every_source_succeeds():
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", [ann()]), StubSource("NSE", [ann("NSE")])])
    assert run.complete is True
    assert run.failed_sources == []


def test_quiet_day_is_complete_with_zero_rows():
    """A holiday: zero announcements, but we know that for certain."""
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE"), StubSource("NSE")])
    assert run.complete is True
    assert len(run.announcements) == 0


def test_zero_rows_from_a_failed_source_is_not_complete():
    """The bug this guards: reading a dead feed as 'no events today'."""
    run = run_ingestion(
        Config(), DAY, DAY, sources=[StubSource("BSE", status=SourceStatus.FAILED, error="timeout")]
    )
    assert run.complete is False
    assert len(run.announcements) == 0
    assert run.failed_sources == ["BSE"]


def test_one_source_down_still_marks_the_run_incomplete():
    run = run_ingestion(
        Config(),
        DAY,
        DAY,
        sources=[StubSource("BSE", [ann()]), StubSource("NSE", status=SourceStatus.FAILED, error="401")],
    )
    assert len(run.announcements) == 1
    assert run.complete is False
    assert run.failed_sources == ["NSE"]


def test_no_sources_at_all_is_not_complete():
    run = run_ingestion(Config(), DAY, DAY, sources=[])
    assert run.complete is False


def test_incompleteness_is_stated_in_the_summary():
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("NSE", status=SourceStatus.FAILED, error="401")])
    text = "\n".join(run.summary_lines())
    assert "INCOMPLETE" in text
    assert "no events" in text  # the warning spells out the misreading to avoid


# -- config-driven construction -------------------------------------------


def test_build_sources_honours_enabled_flags():
    cfg = Config(sources={"bse": SourceConfig(enabled=True), "nse": SourceConfig(enabled=False)})
    assert [s.name for s in build_sources(cfg)] == ["BSE"]


def test_build_sources_defaults_to_all_when_unconfigured():
    assert {s.name for s in build_sources(Config())} == {"BSE", "NSE"}


def test_build_sources_passes_options_through():
    cfg = Config(sources={"bse": SourceConfig(options={"max_pages": 7, "scrip_code": "500325"})})
    bse = next(s for s in build_sources(cfg) if s.name == "BSE")
    assert bse.max_pages == 7
    assert bse.scrip_code == "500325"


def test_build_sources_ignores_unknown_options(caplog):
    cfg = Config(sources={"bse": SourceConfig(options={"nonsense_key": 1})})
    with caplog.at_level("WARNING"):
        sources = build_sources(cfg)
    assert len(sources) == 2
    assert "nonsense_key" in caplog.text


def test_config_round_trips_yaml(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "logging:\n  level: DEBUG\n"
        "sources:\n  bse:\n    enabled: false\n    max_pages: 12\n"
        "  nse:\n    enabled: true\n    timeout_seconds: 45\n"
        "output:\n  directory: out/raw\n"
        "watchlist:\n  - reliance\n  - LT\n"
        "scoring:\n  tier_weights:\n    A: 70\n"
        "backtest:\n  window: [-1, 5]\n"
        "llm:\n  enabled: false\n  model: some-model\n",  # a not-yet-built feature's key
        encoding="utf-8",
    )
    cfg = Config.load(cfg_file)
    assert cfg.logging_level == "DEBUG"
    assert cfg.is_enabled("nse") and not cfg.is_enabled("bse")
    assert cfg.source("bse").options["max_pages"] == 12
    assert cfg.source("nse").timeout_seconds == 45.0
    assert cfg.output_dir.as_posix() == "out/raw"
    assert cfg.watchlist_symbols == {"RELIANCE", "LT"}
    # Built layers' sections are parsed onto their own fields...
    assert cfg.scoring["tier_weights"]["A"] == 70
    assert cfg.backtest_window == (-1, 5)
    # ...while keys for features that do not exist yet survive untouched.
    assert cfg.extra["llm"]["enabled"] is False


def test_missing_config_falls_back_to_defaults(tmp_path):
    cfg = Config.load(tmp_path / "absent.yaml")
    assert cfg.is_enabled("bse") is True
    assert cfg.watchlist_symbols == set()


def test_shipped_config_is_valid():
    cfg = Config.load()
    assert cfg.is_enabled("bse") and cfg.is_enabled("nse")
    assert cfg.source("nse").options["max_range_days"] == 30


# -- persistence ----------------------------------------------------------


def test_persist_writes_json_csv_and_manifest(tmp_path):
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", [ann()])])
    paths = persist(run, tmp_path)

    payload = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert payload["manifest"]["complete"] is True
    assert payload["manifest"]["total_announcements"] == 1
    assert payload["announcements"][0]["nse_symbol"] == "RELIANCE"

    csv_text = paths["csv"].read_text(encoding="utf-8")
    assert csv_text.splitlines()[0] == ",".join(FLAT_COLUMNS)
    assert "RELIANCE" in csv_text
    assert "raw" not in csv_text.splitlines()[0]

    assert json.loads(paths["manifest"].read_text(encoding="utf-8"))["from_date"] == "2026-07-29"


def test_incomplete_run_is_flagged_in_the_filename(tmp_path):
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", status=SourceStatus.FAILED, error="boom")])
    paths = persist(run, tmp_path)
    assert "INCOMPLETE" in paths["json"].name
    assert json.loads(paths["json"].read_text(encoding="utf-8"))["manifest"]["complete"] is False


def test_snapshots_do_not_overwrite_each_other(tmp_path):
    """A later failed run must not clobber an earlier good snapshot."""
    good = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", [ann()])])
    good.started_at = datetime(2026, 7, 29, 10, 0, tzinfo=timezone.utc)
    bad = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", status=SourceStatus.FAILED, error="x")])
    bad.started_at = datetime(2026, 7, 29, 11, 0, tzinfo=timezone.utc)

    persist(good, tmp_path)
    persist(bad, tmp_path)
    assert len(list(tmp_path.glob("announcements_*.json"))) == 2
    assert len(list(tmp_path.glob("announcements_*_INCOMPLETE.json"))) == 1


def test_manifest_records_per_source_errors():
    run = run_ingestion(
        Config(),
        DAY,
        DAY,
        sources=[StubSource("BSE", [ann()]), StubSource("NSE", status=SourceStatus.FAILED, error="HTTP 401")],
    )
    entries = {s["source"]: s for s in run.manifest()["sources"]}
    assert entries["NSE"]["status"] == "failed"
    assert entries["NSE"]["error"] == "HTTP 401"
    assert entries["BSE"]["error"] is None


def test_utf8_content_round_trips(tmp_path):
    """The cp1252 crash this project must never hit."""
    rupee = ann(sid="utf8", headline="Order worth ₹4,250 crore — L&T’s largest")
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", [rupee])])
    paths = persist(run, tmp_path)
    assert "₹4,250 crore — L&T’s largest" in paths["csv"].read_text(encoding="utf-8")
    assert "₹" in paths["json"].read_text(encoding="utf-8")


def test_to_dataframe_shape():
    run = run_ingestion(Config(), DAY, DAY, sources=[StubSource("BSE", [ann(), ann(sid="2")])])
    df = to_dataframe(run.announcements)
    assert list(df.columns) == FLAT_COLUMNS
    assert len(df) == 2


def test_empty_run_dataframe_still_has_columns():
    df = to_dataframe([])
    assert list(df.columns) == FLAT_COLUMNS
    assert df.empty


def test_manifest_of_a_bare_run_is_serialisable():
    run = IngestRun(from_date=DAY, to_date=DAY, started_at=datetime.now(timezone.utc))
    assert json.dumps(run.manifest())  # no non-serialisable leftovers
