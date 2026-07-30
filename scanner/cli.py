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

    if not args.dry_run:
        persist(run, args.output_dir or config.output_dir)
    else:
        print("(--dry-run: nothing written)")

    # Non-zero exit on an incomplete run so a scheduled job surfaces the gap
    # instead of quietly recording an empty day.
    return 0 if run.complete else 1


if __name__ == "__main__":
    sys.exit(main())
