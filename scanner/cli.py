"""Layer 1 command line entry point.

    python -m scanner.cli --date today
    python -m scanner.cli --from 2026-07-01 --to 2026-07-29 --source bse
    python -m scanner.cli --date 2026-07-29 --dry-run
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta

from .config import Config
from .ingest import build_sources, persist, run_ingestion
from .models import IST


def _parse_date(text: str) -> date:
    text = text.strip().lower()
    today = datetime.now(IST).date()  # "today" means the Indian trading day
    if text == "today":
        return today
    if text == "yesterday":
        return today - timedelta(days=1)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(f"Unrecognised date {text!r} (use YYYY-MM-DD, 'today' or 'yesterday')")


def _print_backtest(announcements: list, config: Config) -> None:
    """Layer 6 diagnostic: the event study over the ingested range."""
    from .backtest import PriceStore, run_event_study
    from .classify import classify_all
    from .score import score_all

    log = logging.getLogger("scanner.cli")
    csv_path = config.prices_csv
    if csv_path is None:
        log.error("backtest.prices_csv is not configured — the event study cannot run")
        return

    prices = PriceStore.from_csv(csv_path, benchmark=str(config.backtest.get("benchmark", "NIFTY")))
    store = load_fundamentals_for_cli(config)
    scored = score_all(classify_all(announcements), store)

    result = run_event_study(
        scored,
        prices,
        window=config.backtest_window,
        estimate_beta=bool(config.backtest.get("estimate_beta", False)),
        tiers=tuple(str(t) for t in (config.backtest.get("tiers") or ["A"])),
        permutations=int(config.backtest.get("permutations", 2000)),
    )

    print()
    print("=" * 78)
    print(result.verdict())
    print("=" * 78)
    if result.skipped:
        print("\nEvents excluded:")
        for reason, count in sorted(result.skipped.items()):
            print(f"  {count:>5}  {reason}")


def load_fundamentals_for_cli(config: Config):
    from .pipeline import load_fundamentals

    return load_fundamentals(config)


def _print_scores(announcements: list, config: Config) -> None:
    """Layer 3 diagnostic: the ranked feed with each score's derivation.

    Still not the daily report -- watchlist splitting is Layer 4 and formatting
    is Layer 5. Imported locally so a plain Layer 1 run pays for neither.
    """
    from .classify import classify_all
    from .score import FundamentalsStore, ScoringWeights, rank, score_all, score_summary

    log = logging.getLogger("scanner.cli")
    weights = ScoringWeights.from_config(config.scoring)
    csv_path = config.fundamentals_csv
    store = FundamentalsStore.from_csv(csv_path) if csv_path else None
    if store is not None and len(store) == 0:
        log.warning(
            "No fundamentals loaded from %s -- magnitudes will be reported as unknown, "
            "not assumed to be average",
            csv_path,
        )

    scored = score_all(classify_all(announcements), store, weights)
    summary = score_summary(scored)
    ranked = rank(scored)

    print()
    print(
        f"Scored {summary['total']}: {summary['ranked']} ranked "
        f"({summary['positive']} positive, {summary['negative']} negative), "
        f"{summary['zero_scored']} unranked (noise or unjudged)"
    )
    if summary["needed_magnitude"]:
        print(
            f"  magnitude unknown for {summary['magnitude_unknown']}/{summary['needed_magnitude']} "
            f"events needing a denominator ({summary['magnitude_unknown_rate']:.0%}) -- "
            f"these are flagged, not assumed average"
        )
    if summary["direction_unresolved"]:
        print(f"  {summary['direction_unresolved']} directionally unresolved (scored 0, not suppressed)")
    print(f"  mean confidence {summary['mean_confidence']:.2f}")

    if not ranked:
        print("\nNo ranked value events.")
        return

    print(f"\n{'SCORE':>7} {'CONF':>5} {'TICKER':12} {'EVENT_TYPE':24} RATIONALE")
    for item in ranked:
        ann, cls, score = item.announcement, item.classification, item.score
        ticker = ann.nse_symbol or ann.bse_scrip_code or ann.company_name[:12]
        flag = "" if score.magnitude_known else " [unsized]"
        print(
            f"{score.value:>+7.1f} {score.confidence:>5.2f} {ticker:12} "
            f"{cls.event_type.value:24} {score.rationale}{flag}"
        )


def _print_classification(announcements: list) -> None:
    """Layer 2 diagnostic: tier breakdown and the value events found.

    Deliberately not the daily report -- ranking and formatting are Layer 5.
    Imported locally so Layer 1 runs do not pay for Layer 2 at all.
    """
    from .classify import classify_all, coverage_summary

    items = classify_all(announcements)
    summary = coverage_summary(items)
    counts = summary["tier_counts"]

    print()
    print(
        f"Classified {summary['total']}: "
        f"A={counts['A']} B={counts['B']} C={counts['C']} unknown={counts['UNKNOWN']} "
        f"(value events {summary['value_events']}, suppressed {summary['suppressed_noise']})"
    )
    if summary["total"]:
        print(
            f"  unknown rate {summary['unknown_rate']:.1%} -- unrecognised filings are flagged for "
            f"review, not suppressed"
        )
    if summary["needs_review"]:
        print(f"  {summary['needs_review']} flagged for review (low confidence or contested)")

    value_events = [i for i in items if i.classification.is_value_event]
    if value_events:
        print("\nValue events:")
        for item in value_events:
            ann, cls = item.announcement, item.classification
            ticker = ann.nse_symbol or ann.bse_scrip_code or ann.company_name[:18]
            print(f"  [{cls.tier.value}] {ticker:12} {cls.event_type.value:24} {cls.rationale}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scanner", description="Layer 1: ingest BSE/NSE corporate announcements")
    p.add_argument("--config", default=None, help="path to config.yaml (default: config/config.yaml)")
    p.add_argument("--date", type=_parse_date, help="single day to fetch ('today', 'yesterday', YYYY-MM-DD)")
    p.add_argument("--from", dest="from_date", type=_parse_date, help="range start")
    p.add_argument("--to", dest="to_date", type=_parse_date, help="range end")
    p.add_argument(
        "--source",
        action="append",
        choices=["bse", "nse"],
        help="restrict to this source (repeatable); default is every source enabled in config",
    )
    p.add_argument("--output-dir", default=None, help="override output directory")
    p.add_argument(
        "--classify",
        action="store_true",
        help="run the Layer 2 rule-based classifier and print a tier breakdown (diagnostic; "
        "the ranked report is Layer 5)",
    )
    p.add_argument(
        "--score",
        action="store_true",
        help="run Layers 2+3 and print the ranked feed with each score's derivation "
        "(diagnostic; the daily report is Layer 5). Implies --classify's work.",
    )
    p.add_argument(
        "--report",
        action="store_true",
        help="run every built layer and write the daily report (markdown + JSON + CSV) "
        "into the output directory. This is the actual deliverable.",
    )
    p.add_argument(
        "--backtest",
        action="store_true",
        help="run the Layer 6 event study over the ingested range. Needs a price history "
        "(backtest.prices_csv) and a range long enough to contain events — a single day "
        "cannot validate anything.",
    )
    p.add_argument("--dry-run", action="store_true", help="fetch and summarise, write nothing")
    p.add_argument("--log-level", default=None, help="DEBUG/INFO/WARNING/ERROR")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = Config.load(args.config)

    logging.basicConfig(
        level=getattr(logging, (args.log_level or config.logging_level), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    log = logging.getLogger("scanner.cli")

    if args.date and (args.from_date or args.to_date):
        log.error("Use either --date or --from/--to, not both")
        return 2
    if args.date:
        from_date = to_date = args.date
    elif args.from_date or args.to_date:
        from_date = args.from_date or args.to_date
        to_date = args.to_date or args.from_date
    else:
        from_date = to_date = datetime.now(IST).date()
        log.info("No date given; defaulting to today in IST (%s)", from_date)

    if from_date > to_date:
        log.error("--from %s is after --to %s", from_date, to_date)
        return 2

    # The CLI always resolves the source list itself and passes it down, so
    # there is exactly one construction path regardless of --source.
    sources = build_sources(config)
    if args.source:
        wanted = {s.lower() for s in args.source}
        sources = [s for s in sources if s.name.lower() in wanted]
        disabled = wanted - {s.name.lower() for s in sources}
        if disabled:
            log.error("Requested source(s) %s are disabled in config", ", ".join(sorted(disabled)))
            return 2

    run = run_ingestion(config, from_date, to_date, sources=sources)

    for line in run.summary_lines():
        print(line)

    if args.classify:
        _print_classification(run.announcements)
    if args.score:
        _print_scores(run.announcements, config)

    if args.backtest:
        if from_date == to_date:
            log.warning(
                "--backtest over a single day (%s) cannot validate anything; pass a range "
                "spanning months of events",
                from_date,
            )
        _print_backtest(run.announcements, config)

    output_dir = args.output_dir or config.output_dir

    if args.report:
        from .pipeline import load_fundamentals, run_pipeline, write_report

        result = run_pipeline(
            config, from_date, to_date, store=load_fundamentals(config), run=run
        )
        counts = result.feed.counts()
        print(
            f"\nReport: {result.feed.total_ranked} ranked value events "
            f"({counts['watchlist']} watchlist, {counts['market_wide']} market-wide), "
            f"{counts['suppressed']} suppressed"
        )
        if not result.complete:
            print("  the report is tagged INCOMPLETE — coverage is not a full picture of the day")
        if args.dry_run:
            print("(--dry-run: report not written)")
        else:
            for kind, path in write_report(result, output_dir).items():
                print(f"  {kind:9} {path}")

    if not args.dry_run:
        persist(run, output_dir)
    else:
        print("(--dry-run: nothing written)")

    # Non-zero exit on an incomplete run so a scheduled job surfaces the gap
    # instead of quietly recording an empty day.
    return 0 if run.complete else 1


if __name__ == "__main__":
    sys.exit(main())
