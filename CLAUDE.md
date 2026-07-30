# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**bharat** (GitHub: `bbm07/bharat`) is a Python system that scans Indian listed-company
disclosures and news and surfaces the **value events** — announcements that plausibly move
the stock — filtering out procedural/compliance noise. See `README.md` for the layer status
table and the Layer 1 schema.

`stock-analyzer.html` is a pre-existing standalone browser tool, unrelated to the pipeline.

## Commands

```bash
pip install -r requirements.txt
python -m pytest tests -q               # full suite, offline, ~0.5s
python -m scanner.cli --date today      # live Layer 1 pull
python scripts/replay_fixtures.py       # offline demo over recorded payloads
```

CI is `.github/workflows/tests.yml` (Linux + Windows, Python 3.11/3.13, plus a cp1252
Windows run and an offline end-to-end replay). There is no linter or type-checker
configured yet.

## Architecture

Six layers, built one at a time. Only Layer 1 exists today.

```
Layer 1  Data ingestion      → scanner/sources/{bse,nse}.py → scanner/ingest.py
Layer 2  Event classifier    → event_type + tier (rules first, LLM behind a config flag)
Layer 3  Materiality scoring → signed score in [-100,+100] from magnitude vs fundamentals
Layer 4  Watchlist match     → filter + rank
Layer 5  Output              → markdown + JSON/CSV feed, optional dashboard
Layer 6  Validation          → event-study backtest (CAR over [-1,+5] days)
```

Keep **classification** (is this a real event?) separate from **scoring** (how big, which
direction?). Do not collapse them into one heuristic.

Layer 1 module map:

- `scanner/models.py` — the `Announcement` schema every source normalises into. Downstream
  layers must never see a BSE- or NSE-shaped dict.
- `scanner/sources/base.py` — the adapter contract: `SourceResult` carries a `SourceStatus`
  alongside the rows.
- `scanner/http_client.py` — session/retry policy; raises `FetchError` rather than
  returning `[]`.
- `scanner/ingest.py` — runs the sources, merges, dedupes, persists snapshots.
- `scanner/config.py` — YAML loading; unknown keys survive on `Config.extra`.

## Conventions that must hold

- **`encoding="utf-8"` on every file read and write.** Route I/O through
  `scanner/utils/io.py`. Indian company names and headlines contain ₹, curly quotes and
  en-dashes that crash the Windows cp1252 default. CSV writes also need `newline=""`.
- **A fetch failure is never "no events".** An empty result with `SourceStatus.OK` means
  the exchange was quiet; `SourceStatus.FAILED` means coverage is unknown. Branch on
  `IngestRun.complete`, never on `len(announcements)`. Never cache a transient failure as
  a permanent state.
- **Preserve exchange category codes verbatim.** `category`/`subcategory` are Layer 2's
  first-pass tier signal — do not clean, title-case or normalise them.
- **Keep `raw`.** Retaining the source payload lets a schema change be re-normalised from
  disk instead of re-fetched.
- **Config-driven.** Watchlist, tier weights, source toggles and the LLM flag live in
  `config/config.yaml`, not in code.
- **IST is a fixed `+05:30` offset**, not `zoneinfo` — Windows/Anaconda often lacks `tzdata`.
- **Ship both `.py` and `.ipynb`.** The `.py` is authoritative for scheduled runs; the
  notebook is for exploration and imports the same modules rather than reimplementing them.
- **Tests stay offline.** Adapters are driven by recorded payloads in `tests/fixtures/`.
  Add a fixture rather than a network call.
- **Reuse existing pipelines** for data sources rather than rebuilding them (the news
  monitoring module, Screener exports, NSE bhavcopy).

## The calibration case

An in-principle approval to merge two **wholly-owned step-down subsidiaries** up into the
parent's material WOS is **Tier C noise**: no economic interest changes hands, nothing
leaves the consolidation boundary, zero impact on consolidated revenue/EBITDA/cash/order
book. The classifier must not flag it as material. It is present in `tests/fixtures/` from
Layer 1 onward, and any LLM pass must be prompted to down-classify internal
reorganisations of wholly-owned entities.

## Honesty bar

Layer 6 exists to check whether `|score|` ordering actually correlates with realised
abnormal returns. Hold the model to the same bar as any trading signal and report a weak
edge as weak.
