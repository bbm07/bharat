from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from scanner.cli import _parse_date, build_parser, main
from scanner.models import IST
from scanner.sources.base import SourceResult, SourceStatus
from test_ingest import StubSource, ann


def test_parse_date_formats():
    assert _parse_date("2026-07-29") == date(2026, 7, 29)
    assert _parse_date("29-07-2026") == date(2026, 7, 29)
    assert _parse_date("today") == datetime.now(IST).date()
    assert _parse_date("yesterday") == datetime.now(IST).date() - timedelta(days=1)


def test_parse_date_rejects_junk():
    with pytest.raises(Exception):
        _parse_date("last tuesday")


def test_single_date_and_range_are_mutually_exclusive(capsys, tmp_path):
    code = main(["--date", "2026-07-29", "--from", "2026-07-01", "--output-dir", str(tmp_path)])
    assert code == 2


def test_inverted_range_is_rejected(tmp_path):
    assert main(["--from", "2026-07-30", "--to", "2026-07-29", "--output-dir", str(tmp_path)]) == 2


def test_dry_run_writes_nothing(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [ann()])])
    code = main(["--date", "2026-07-29", "--dry-run", "--output-dir", str(tmp_path)])
    assert code == 0
    assert list(tmp_path.iterdir()) == []
    assert "nothing written" in capsys.readouterr().out


def test_successful_run_writes_and_exits_zero(monkeypatch, tmp_path):
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [ann()])])
    assert main(["--date", "2026-07-29", "--output-dir", str(tmp_path)]) == 0
    assert list(tmp_path.glob("announcements_*.json"))


def test_incomplete_run_exits_nonzero(monkeypatch, tmp_path):
    """A scheduled job must see a failure, not a silent empty day."""
    monkeypatch.setattr(
        "scanner.cli.build_sources",
        lambda cfg: [StubSource("BSE", status=SourceStatus.FAILED, error="timeout")],
    )
    assert main(["--date", "2026-07-29", "--output-dir", str(tmp_path)]) == 1


def test_source_filter_selects_one_adapter(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        "scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [ann()]), StubSource("NSE", [ann("NSE")])]
    )
    main(["--date", "2026-07-29", "--source", "nse", "--dry-run"])
    out = capsys.readouterr().out
    assert "NSE: ok" in out
    assert "BSE" not in out


def test_source_filter_errors_when_source_disabled(monkeypatch):
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [ann()])])
    assert main(["--date", "2026-07-29", "--source", "nse", "--dry-run"]) == 2


def test_defaults_to_today_in_ist(monkeypatch, capsys):
    captured = {}

    def fake_run(config, from_date, to_date, sources=None):
        captured["from"], captured["to"] = from_date, to_date
        from scanner.ingest import IngestRun

        run = IngestRun(from_date=from_date, to_date=to_date, started_at=datetime.now(IST))
        run.results = [SourceResult(source="BSE", status=SourceStatus.OK)]
        return run

    monkeypatch.setattr("scanner.cli.run_ingestion", fake_run)
    main(["--dry-run"])
    assert captured["from"] == captured["to"] == datetime.now(IST).date()


def test_classify_flag_prints_tier_breakdown(monkeypatch, capsys):
    order = ann(sid="ord", headline="The Company has received an order worth Rs. 900 Crore from NHAI.")
    order.subcategory = "Award of Order / Receipt of Order"
    noise = ann(sid="bm", headline="Intimation of Board Meeting to be held on 05 August 2026.")
    noise.subcategory = "Board Meeting Intimation"
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [order, noise])])

    main(["--date", "2026-07-29", "--classify", "--dry-run"])
    out = capsys.readouterr().out
    assert "A=1" in out and "C=1" in out
    assert "order_win" in out
    assert "board_meeting" not in out  # noise is suppressed from the value-event list


def test_classify_flag_reports_unknowns_as_unjudged(monkeypatch, capsys):
    mystery = ann(sid="?", headline="Please find enclosed the document.")
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [mystery])])
    main(["--date", "2026-07-29", "--classify", "--dry-run"])
    out = capsys.readouterr().out
    assert "unknown=1" in out
    assert "not suppressed" in out


def test_classify_is_off_by_default(monkeypatch, capsys):
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [ann()])])
    main(["--date", "2026-07-29", "--dry-run"])
    assert "Classified" not in capsys.readouterr().out


def test_score_flag_prints_the_ranked_feed(monkeypatch, capsys):
    order = ann(sid="ord", headline="Received a Letter of Award for an order worth Rs. 4,250 Crore.")
    order.subcategory = "Award of Order / Receipt of Order"
    order.nse_symbol = "RELIANCE"
    noise = ann(sid="bm", headline="Intimation of Board Meeting.")
    noise.subcategory = "Board Meeting Intimation"
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [order, noise])])

    main(["--date", "2026-07-29", "--score", "--dry-run"])
    out = capsys.readouterr().out
    assert "1 ranked" in out
    assert "order_win" in out
    assert "unranked (noise or unjudged)" in out


def test_score_flag_reports_unsized_magnitudes(monkeypatch, capsys, caplog, tmp_path):
    """A missing fundamentals file must be surfaced, not silently averaged."""
    unknown = ann(sid="x", headline="Received an order worth Rs. 4,250 Crore.")
    unknown.subcategory = "Award of Order / Receipt of Order"
    unknown.nse_symbol = "GHOSTCO"
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [unknown])])
    monkeypatch.setattr(
        "scanner.config.Config.fundamentals_csv",
        property(lambda self: tmp_path / "absent.csv"),
    )

    with caplog.at_level("WARNING"):
        main(["--date", "2026-07-29", "--score", "--dry-run"])

    out = capsys.readouterr().out
    assert "magnitude unknown for 1/1" in out
    assert "these are flagged, not assumed average" in out
    assert "[unsized]" in out
    # and the operator gets a warning on the log, not just a line in the table
    assert "not assumed to be average" in caplog.text


def test_score_is_off_by_default(monkeypatch, capsys):
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [ann()])])
    main(["--date", "2026-07-29", "--dry-run"])
    assert "Scored" not in capsys.readouterr().out


def test_report_flag_writes_all_three_files(monkeypatch, tmp_path, capsys):
    order = ann(sid="ord", headline="Received an order worth Rs. 4,250 Crore.")
    order.subcategory = "Award of Order / Receipt of Order"
    order.nse_symbol = "RELIANCE"
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [order])])

    assert main(["--date", "2026-07-29", "--report", "--output-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "ranked value events" in out
    assert list(tmp_path.glob("report_20260729.md"))
    assert list(tmp_path.glob("feed_20260729.json"))
    assert list(tmp_path.glob("feed_20260729.csv"))


def test_report_flag_respects_dry_run(monkeypatch, tmp_path, capsys):
    order = ann(sid="ord", headline="Received an order worth Rs. 4,250 Crore.")
    order.subcategory = "Award of Order / Receipt of Order"
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [order])])

    main(["--date", "2026-07-29", "--report", "--dry-run", "--output-dir", str(tmp_path)])
    assert "report not written" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_report_flag_tags_an_incomplete_run(monkeypatch, tmp_path, capsys):
    """A partial report must be distinguishable on disk and in the output."""
    monkeypatch.setattr(
        "scanner.cli.build_sources",
        lambda cfg: [StubSource("BSE", status=SourceStatus.FAILED, error="HTTP 503")],
    )
    assert main(["--date", "2026-07-29", "--report", "--output-dir", str(tmp_path)]) == 1
    assert "tagged INCOMPLETE" in capsys.readouterr().out
    assert list(tmp_path.glob("report_20260729_INCOMPLETE.md"))


def test_report_is_off_by_default(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("scanner.cli.build_sources", lambda cfg: [StubSource("BSE", [ann()])])
    main(["--date", "2026-07-29", "--output-dir", str(tmp_path)])
    assert not list(tmp_path.glob("report_*.md"))


def test_parser_rejects_unknown_source():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--source", "mcx"])
