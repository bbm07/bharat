"""Run the real Layer 1 pipeline over recorded exchange payloads.

Why this exists: the live pull needs reachable exchange hosts. This script
drives the *same* adapters, orchestrator and persistence code from the recorded
payloads in ``tests/fixtures/``, so the schema and the end-to-end flow can be
inspected anywhere -- CI, a locked-down network, or a machine that has never
had a successful BSE call.

It is a demo/inspection tool, not a data source. For real data:

    python -m scanner.cli --date today

Usage:
    python scripts/replay_fixtures.py [--output-dir DIR] [--fail-nse]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import FakeResponse, FakeSession, load_fixture  # noqa: E402
from scanner.config import Config  # noqa: E402
from scanner.ingest import persist, run_ingestion, to_dataframe  # noqa: E402
from scanner.score import FundamentalsStore  # noqa: E402
from scanner.sources.bse import BSEAnnouncementSource  # noqa: E402
from scanner.sources.nse import NSEAnnouncementSource  # noqa: E402

DAY = date(2026, 7, 29)


def direction_word(direction: int) -> str:
    return {1: "positive", -1: "negative"}.get(direction, "ambiguous")


def bse_source() -> BSEAnnouncementSource:
    pages = [load_fixture("bse_announcements_page1.json"), load_fixture("bse_announcements_page2.json")]

    def handler(url: str, params: dict[str, Any] | None) -> FakeResponse:
        page = int((params or {}).get("pageno", 1))
        if page <= len(pages):
            return FakeResponse(pages[page - 1])
        return FakeResponse({"Table": [], "Table1": [{"ROWCNT": 6}]})

    return BSEAnnouncementSource(session=FakeSession(handler), page_size_hint=4)


def nse_source(fail: bool = False) -> NSEAnnouncementSource:
    rows = load_fixture("nse_announcements.json")

    def handler(url: str, params: dict[str, Any] | None) -> FakeResponse:
        if "api/" not in url:
            return FakeResponse(None, status_code=200, text="<html>bootstrap</html>")
        if fail:
            return FakeResponse(None, status_code=503, text="Service Unavailable")
        return FakeResponse(rows)

    return NSEAnnouncementSource(session=FakeSession(handler))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Replay recorded exchange payloads through Layer 1")
    p.add_argument("--output-dir", default=None, help="write a snapshot here (default: don't write)")
    p.add_argument("--fail-nse", action="store_true", help="simulate NSE being down, to show degradation")
    p.add_argument("--classify", action="store_true", help="also run the Layer 2 classifier over the result")
    p.add_argument("--score", action="store_true", help="also run Layer 3 scoring (implies --classify)")
    p.add_argument(
        "--report",
        action="store_true",
        help="render the full daily report (Layers 4+5) to stdout; use --output-dir to also write files",
    )
    p.add_argument(
        "--watchlist",
        default="RELIANCE,LT",
        help="comma-separated watchlist for the demo report (default: RELIANCE,LT)",
    )
    p.add_argument(
        "--no-fundamentals",
        action="store_true",
        help="score without a fundamentals file, to show how unsized magnitudes are reported",
    )
    p.add_argument("--log-level", default="WARNING")
    args = p.parse_args(argv)

    logging.basicConfig(level=args.log_level, format="%(levelname)-7s %(name)s: %(message)s")

    run = run_ingestion(Config(), DAY, DAY, sources=[bse_source(), nse_source(fail=args.fail_nse)])

    print("=" * 100)
    for line in run.summary_lines():
        print(line)
    print("=" * 100)

    df = to_dataframe(run.announcements)
    with __import__("pandas").option_context("display.width", 200, "display.max_colwidth", 46):
        print("\nFlat view (subset of columns):\n")
        print(
            df[["disclosed_at", "source", "nse_symbol", "bse_scrip_code", "subcategory", "headline"]].to_string(
                index=False
            )
        )

    print("\nOne full record as normalised JSON:\n")
    sample = next((a for a in run.announcements if a.source == "BSE" and a.subcategory == "Scheme of Arrangement"), None)
    if sample is not None:
        print(json.dumps(sample.to_dict(), indent=2, ensure_ascii=False, default=str))

    if args.classify or args.score:
        from scanner.classify import classify_all, coverage_summary

        items = classify_all(run.announcements)
        print("\n" + "=" * 100)
        print("Layer 2 classification\n")
        header = f"{'TIER':5} {'SRC':4} {'TICKER':11} {'EVENT_TYPE':24} {'CONF':5} {'REVIEW':7} SUBCATEGORY"
        print(header)
        print("-" * len(header))
        for item in sorted(items, key=lambda i: (i.classification.tier.value, i.announcement.source)):
            cls, ann = item.classification, item.announcement
            ticker = ann.nse_symbol or ann.bse_scrip_code or "-"
            print(
                f"{cls.tier.value:5} {ann.source:4} {ticker:11} {cls.event_type.value:24} "
                f"{cls.confidence:<5.2f} {'yes' if cls.needs_review else '-':7} {ann.subcategory[:40]}"
            )
        print("\nCoverage:\n")
        print(json.dumps(coverage_summary(items), indent=2))

        print("\nThe calibration case:\n")
        for item in items:
            if item.classification.is_wholly_owned_internal_reorg:
                ann = item.announcement
                print(f"  {ann.source} {ann.nse_symbol or ann.bse_scrip_code} -> "
                      f"tier {item.classification.tier.value}, {item.classification.event_type.value}")
                print(f"    {item.classification.rationale}")

    if args.score:
        # Config and FundamentalsStore are imported at module scope; a local
        # import of either here would shadow it for the whole function and break
        # the uses above and below.
        from scanner.score import ScoringWeights, rank, score_all, score_summary

        config = Config.load()
        weights = ScoringWeights.from_config(config.scoring)
        store = (
            None
            if args.no_fundamentals
            else FundamentalsStore.from_csv(ROOT / "tests" / "fixtures" / "fundamentals_sample.csv")
        )

        scored = score_all(items, store, weights)
        print("\n" + "=" * 100)
        print(
            "Layer 3 scoring"
            + (" (no fundamentals -- magnitudes reported as unknown)" if args.no_fundamentals else "")
            + "\n"
        )
        header = f"{'SCORE':>7} {'CONF':>5} {'DIR':>9} {'TICKER':11} {'EVENT_TYPE':22} {'BASIS':13} SIZED"
        print(header)
        print("-" * len(header))
        for item in rank(scored):
            ann, cls, sc = item.announcement, item.classification, item.score
            ticker = ann.nse_symbol or ann.bse_scrip_code or "-"
            print(
                f"{sc.value:>+7.1f} {sc.confidence:>5.2f} {direction_word(sc.direction):>9} {ticker:11} "
                f"{cls.event_type.value:22} {str(sc.magnitude_basis or '-'):13} "
                f"{'yes' if sc.magnitude_known else 'NO'}"
            )

        print("\nSummary:\n")
        print(json.dumps(score_summary(scored), indent=2))

        print("\nWhy the numbers matter (rationales carry the arithmetic):\n")
        for item in rank(scored):
            ticker = item.announcement.nse_symbol or item.announcement.bse_scrip_code
            print(f"  {ticker} ({item.score.value:+.1f}):")
            print(f"    {item.score.rationale}")

    if args.report:
        from scanner.pipeline import run_pipeline, write_report

        config = Config.load()
        config.watchlist = [s.strip() for s in args.watchlist.split(",") if s.strip()]
        store = (
            None
            if args.no_fundamentals
            else FundamentalsStore.from_csv(ROOT / "tests" / "fixtures" / "fundamentals_sample.csv")
        )
        result = run_pipeline(config, DAY, DAY, store=store, run=run)

        print("\n" + "=" * 100)
        print("Layers 4+5 — the daily report\n")
        print(result.markdown)

        if args.output_dir:
            for kind, path in write_report(result, args.output_dir).items():
                print(f"  {kind:9} {path}")

    print("\nRun manifest:\n")
    print(json.dumps(run.manifest(), indent=2))

    if args.output_dir:
        print()
        persist(run, args.output_dir)

    return 0


if __name__ == "__main__":
    sys.exit(main())
