# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**bharat** (GitHub: `bbm07/bharat`) is a Python system that scans Indian listed-company
disclosures and news and surfaces the **value events** — announcements that plausibly move
the stock — filtering out procedural/compliance noise. See `README.md` for the layer status
table, the Layer 1 schema and the Layer 2 precedence rules.

`stock-analyzer.html` is a pre-existing standalone browser tool, unrelated to the pipeline.

## Commands

```bash
pip install -r requirements.txt
python -m pytest tests -q               # full suite, offline, ~0.5s
python -m scanner.cli --date today                 # live Layer 1 pull
python -m scanner.cli --date today --classify      # + Layer 2 tier breakdown
python -m scanner.cli --date today --score         # + Layer 3 ranked feed
python -m scanner.cli --date today --report        # + Layers 4+5: writes the daily report
python -m scanner.cli --from A --to B --backtest   # Layer 6 event study (needs prices + range)
python scripts/replay_fixtures.py --report         # offline demo over recorded payloads
```

CI is `.github/workflows/tests.yml` (Linux + Windows, Python 3.11/3.13, plus a cp1252
Windows run and an offline end-to-end replay). There is no linter or type-checker
configured yet.

## Architecture

All six layers exist. What does NOT exist: the optional LLM second pass, the optional
dashboard, RSS/news sources, and PDF text extraction.

```
Layer 1  Data ingestion      → scanner/sources/{bse,nse}.py → scanner/ingest.py
Layer 2  Event classifier    → scanner/classify/ (rules; LLM pass still behind a config flag)
Layer 3  Materiality scoring → scanner/score/ (signed [-100,+100]; uncalibrated)
Layer 4  Watchlist match     → scanner/watchlist.py (multi-key: symbol/ISIN/scrip code)
Layer 5  Output              → scanner/report/ (markdown + JSON/CSV; no dashboard yet)
Layer 6  Validation          → scanner/backtest/ (event study, CAR over [-1,+5] sessions)
```

`scanner/pipeline.py` wires them together — use `run_pipeline()` rather than re-assembling
the layers in new callers.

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

Layer 2 module map:

- `scanner/classify/taxonomy.py` — `EventType`, `Tier`, `TIER_OF`, `RATIONALE`, `Classification`.
- `scanner/classify/rules.py` — the internal-reorg suppressor, `CATEGORY_RULES`,
  `KEYWORD_RULES`, and `AMBIGUOUS_RULES` (the only codes text may re-tier).
- `scanner/classify/engine.py` — precedence resolution and the aggregate helpers.

Adding a rule: prefer a `CATEGORY_RULES` entry over a keyword — the exchange's own code is a
better signal than free-text guessing. Only add to `AMBIGUOUS_RULES` when the code genuinely
cannot settle the tier on its own.

Layer 3 module map:

- `scanner/score/amounts.py` — money/percent/rating-notch extraction; everything monetary
  normalises to **INR crore**.
- `scanner/score/fundamentals.py` — `Fundamentals` + `FundamentalsStore` (Screener CSV).
- `scanner/score/weights.py` — base weights, magnitude curves, surprise cues.
- `scanner/score/direction.py` — the +1/-1/0 call.
- `scanner/score/engine.py` — the formula, `Score`, `rank()`, `score_summary()`.

Layers 4-5 module map:

- `scanner/watchlist.py` — `Watchlist` (entries classified by shape) and `split_feed()`.
- `scanner/report/markdown.py` — the daily report; coverage warning goes first.
- `scanner/report/feed.py` — JSON/CSV feed and the run manifest.
- `scanner/pipeline.py` — `run_pipeline()` / `write_report()`.

**BSE rows carry a scrip code and no NSE symbol.** Any code that matches announcements to a
user-supplied list must go through `Watchlist.matches(ann, store)`, which cross-references the
fundamentals file — a naive `ann.nse_symbol in watchlist` silently drops every BSE filing.

Layer 6 module map:

- `scanner/backtest/prices.py` — `PriceStore` (long-format CSV from bhavcopy),
  `effective_event_day()` (post-15:30 filings roll to the next session).
- `scanner/backtest/stats.py` — Spearman/Pearson and a permutation test; no scipy.
- `scanner/backtest/eventstudy.py` — `compute_car()`, `run_event_study()`, `EventStudyResult`.

Windows are in **trading days**, computed by position in the price series. An incomplete
window is dropped, never truncated — a 3-day CAR is not comparable to a 7-day one.

## Conventions that must hold

- **`encoding="utf-8"` on every file read and write.** Route I/O through
  `scanner/utils/io.py`. Indian company names and headlines contain ₹, curly quotes and
  en-dashes that crash the Windows cp1252 default. CSV writes also need `newline=""`.
- **A fetch failure is never "no events".** An empty result with `SourceStatus.OK` means
  the exchange was quiet; `SourceStatus.FAILED` means coverage is unknown. Branch on
  `IngestRun.complete`, never on `len(announcements)`. Never cache a transient failure as
  a permanent state.
- **Preserve exchange category codes verbatim.** `category`/`subcategory` are Layer 2's
  first-pass tier signal — do not clean, title-case or normalise them. Layer 2 normalises
  only a local copy at match time (`rules.normalise`); it never mutates the record.
- **An unrecognised filing is not noise.** `Tier.UNKNOWN` exists so unclassified disclosures
  surface with `needs_review=True` instead of being silently filed as Tier C. Never default
  unknowns into the suppressed bucket, and keep reporting `unknown_rate`.
- **Missing fundamentals are not a magnitude of 1.0.** The Layer 3 analogue of the rule above.
  When a magnitude basis applies but the denominator is absent, use the explicit
  `MAGNITUDE_UNKNOWN` (below 1.0), drop confidence, set `magnitude_known=False`, and keep
  reporting `magnitude_unknown_rate`. Never let a missing denominator become a neutral
  multiplier — that produces a confident-looking number with nothing behind it. Same for FX:
  do not guess a rate to convert a foreign-currency deal value.
- **Blank spreadsheet cells stay `None`, never 0.0.** An unknown revenue and a revenue of zero
  are different facts; only one is a valid denominator.
- **Keep classification and scoring separate.** Layer 3 reads Layer 2's verdict and never
  re-classifies; Layer 2 emits no score or direction.
- **Keywords must not escalate an unambiguous Tier C code.** Compliance boilerplate mentions
  material-sounding words ("...after declaration of financial results"). Only rules listed in
  `AMBIGUOUS_RULES` may be re-tiered by text. The one exception is the internal-reorg
  suppressor, which outranks everything.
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

The suppressor that handles it (`rules.detect_internal_reorg`) requires a merger/scheme
*context* **and** a wholly-owned signal, and stands down when third-party deal markers appear —
otherwise it would swallow a genuine acquisition that happens to say "will become a
wholly-owned subsidiary". When both readings are live, resolve **upward** to Tier A and flag
it: a missed acquisition costs far more than one extra row to review. Guarded in
`tests/test_classify.py` and end-to-end in `tests/test_pipeline_layer2.py`.

## Honesty bar

Layer 6 exists to check whether `|score|` ordering actually correlates with realised
abnormal returns. Hold the model to the same bar as any trading signal and report a weak
edge as weak.

Layer 6 exists but **has only ever run against synthetic random-walk prices**, where it
correctly reports no relationship. Until it runs on real bhavcopy history, every score is an
untested hypothesis. Do not add language anywhere — report footer, README, docstrings, commit
messages — implying the scoring is validated, predictive or calibrated. The report footer and
`manifest.scores_calibrated: false` say so explicitly; keep it that way.

When changing Layer 6, keep the **two-sided** test: the study must report no edge on random
prices *and* detect a planted effect. A backtest that always says "no edge" passes a one-sided
check while being useless. Both directions are asserted in `tests/test_backtest.py` and CI.

Every known bias in the study (no sector benchmark, no confounding-event control, clustered
returns, survivorship) favours finding edge that is not there. Keep that list current in the
README rather than quietly dropping items from it.
