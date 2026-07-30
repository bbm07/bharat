# bharat — Indian Equity Value-Event Scanner

Scans Indian listed-company disclosures and surfaces the **value events** — announcements
that plausibly move the stock — while suppressing procedural/compliance noise.

## Status

| Layer | Scope | State |
|-------|-------------------------------------------|-------------|
| 1 | Data ingestion (BSE + NSE announcements) | **built** |
| 2 | Event classifier (`event_type` + tier) | **built** (rules; LLM pass pending) |
| 3 | Materiality scoring vs fundamentals | **built** (uncalibrated — see Layer 6) |
| 4 | Watchlist match + ranking | **built** |
| 5 | Markdown / JSON / CSV feed | **built** (dashboard not built) |
| 6 | Event-study backtest (CAR validation) | **built** (needs real prices) |

`stock-analyzer.html` is a pre-existing standalone browser tool, unrelated to this pipeline.

## Install

```
pip install -r requirements.txt
```

Everything ships with Anaconda. CI verifies Python 3.11 and 3.13 on both Linux and Windows;
older versions are untested.

## Run

```bash
# one trading day, every source enabled in config
python -m scanner.cli --date today

# ingest + classify (Layer 2 tier breakdown)
python -m scanner.cli --date today --classify

# ingest + classify + score (Layer 3 ranked feed)
python -m scanner.cli --date today --score

# the actual deliverable: writes report_<date>.md + feed_<date>.{json,csv}
python -m scanner.cli --date today --report

# a range, one source, no files written
python -m scanner.cli --from 2026-07-01 --to 2026-07-29 --source bse --dry-run

# offline demo: recorded payloads through the real pipeline
python scripts/replay_fixtures.py
python scripts/replay_fixtures.py --classify              # + Layer 2 verdicts
python scripts/replay_fixtures.py --score                 # + Layer 3 ranked feed
python scripts/replay_fixtures.py --report                # + Layers 4+5 daily report
python scripts/replay_fixtures.py --score --no-fundamentals   # shows the unsized path
python scripts/replay_fixtures.py --fail-nse --report      # shows graceful degradation
```

Exit code is **0** for a complete run and **1** for an incomplete one, so a scheduled
job surfaces a gap instead of recording an empty day.

```bash
# Layer 6: does the score predict anything? Needs a price history and a long range.
python -m scanner.cli --from 2026-01-01 --to 2026-06-30 --backtest
```

Notebooks (`01_layer1_ingestion`, `02_layer2_classifier`, `03_layer3_scoring`,
`04_layers45_report`, `05_layer6_eventstudy` in `notebooks/`) are exploration only. They import
the same modules as the CLI; nothing is reimplemented there.

## Layer 1 — the normalised schema

Every source collapses into one `Announcement` record (`scanner/models.py`). Downstream
layers never see a BSE- or NSE-shaped dict.

| Field | Notes |
|-------|-------|
| `source`, `source_id` | provenance; `source_id` is the native exchange id |
| `source_reliability` | exchange filing = 1.0; wire/PR and secondary news score lower |
| `company_name`, `nse_symbol`, `bse_scrip_code`, `isin` | identity. NSE gives the symbol, BSE the scrip code |
| `industry` | NSE only; Layer 6 needs a sector to benchmark abnormal returns |
| `disclosed_at` | exchange timestamp, tz-aware **IST** |
| `fetched_at` | our clock, **UTC**. The pair measures ingestion lag |
| `category`, `subcategory` | **the exchange's own codes, verbatim** — Layer 2's first-pass tier signal |
| `headline`, `body` | text, whitespace-collapsed |
| `attachment_url`, `attachment_size_bytes` | PDF, for Layer 2's second pass |
| `source_url` | clickable link for the report |
| `raw` | untouched source payload |
| `dedupe_key` | stable within-source identity; re-pulling a day cannot duplicate |
| `content_fingerprint` | best-effort cross-source match (see caveat below) |

Outputs per run, in `data/raw/`: `announcements_<range>_<stamp>.json` (with `raw`),
a flat `.csv`, and a `manifest_*.json`. Filenames carry the run timestamp, so a later
failed run can never overwrite an earlier good snapshot of the same day.

### An incomplete pull is never presented as a complete one

The single most damaging failure mode in this domain is reading a dead feed as a quiet
market. So the status is part of the result, not just the rows:

- `SourceStatus.OK` with zero rows → the exchange genuinely had nothing (holiday, quiet day).
- `SourceStatus.FAILED` → coverage **unknown** for that range. Never "no events".
- `IngestRun.complete` is false if any attempted source failed; the snapshot filename is
  tagged `_INCOMPLETE` and the manifest records the per-source error.

Downstream layers must branch on `run.complete`, not on `len(run.announcements)`.

Partial data is kept rather than discarded — if BSE page 1 succeeds and page 2 times out,
page 1's rows are returned *and* the range is flagged incomplete.

### Retry policy

Retried with jittered exponential backoff: connection errors, timeouts, and HTTP
429/500/502/503/504. **Not** retried: 403/404 (an answer, not a hiccup) and local proxy
tunnel denials (an egress-policy decision — common on corporate networks, and it will
refuse the next attempt identically).

### Source-specific behaviour

- **BSE** (`api.bseindia.com`) — paginated; stops early on row-count exhaustion, a short
  page, or the duplicate page BSE returns past the end instead of an empty one. Requires
  a browser `User-Agent` plus a bseindia `Referer`/`Origin`. Carries the richer
  category/subcategory pair.
- **NSE** (`www.nseindia.com`) — JSON endpoints 401 a cold session; the adapter loads HTML
  pages first for the `nsit`/`nseappid` cookies, and re-handshakes **once** if they lapse
  mid-run. Long ranges are chunked to `max_range_days`. Carries the trading symbol, which
  the watchlist and price-based validation need.

Both are fetched: neither alone gives symbol *and* rich category codes.

Field names are read through per-source alias tables. When an exchange renames a field,
that costs one column, not the whole pull; unrecognisable rows are quarantined on
`SourceResult.unparsed` rather than dropped silently.

### Known limitation — cross-source duplicate matching

BSE and NSE both carry the same filing, and `content_fingerprint` (company + date +
headline) is a *best-effort* link. BSE usually prefixes its own boilerplate
("X has informed the Exchange that ..."), so real pairs frequently fingerprint
**differently**. Treat a match as a strong duplicate signal and a non-match as
inconclusive. Reliable linking needs ISIN/symbol mapping plus fuzzy text comparison —
deliberately left downstream. Layer 1 keeps both copies, since they carry different
category codes and Layer 2 may want each.

## Layer 2 — the classifier

`classify(announcement) -> Classification` (`scanner/classify/`). Produces an `event_type`
and a `tier`, plus confidence, a one-line rationale, the rules that fired, and the matched
evidence. It deliberately produces **no score and no direction** — that is Layer 3. Keeping
"is this a real event?" apart from "how big, which way?" is what stops the two collapsing into
one unfalsifiable heuristic.

| Tier | Meaning |
|------|---------|
| A | high price-materiality — true value events |
| B | conditional — materiality depends on the content |
| C | procedural noise, suppressed by default |
| `UNKNOWN` | unrecognised — flagged for review, **not** treated as noise |

`UNKNOWN` is a separate tier on purpose. Defaulting unrecognised filings to Tier C would hide
real events behind a plausible-looking filter, so they surface with `needs_review=True` and
`coverage_summary()` reports the `unknown_rate` rather than burying it.

### Precedence

1. **The internal-reorg suppressor** — overrides everything, including a Tier A category code.
2. **Exchange category/subcategory codes** — authoritative for tier (confidence 0.90).
3. **Keyword patterns** over headline/body — only where step 2 is silent or gives a
   known-ambiguous answer (confidence 0.60).

Keywords are **not** allowed to escalate an unambiguous Tier C code. A trading-window notice
legitimately reads "... until 48 hours after declaration of financial results"; letting a
`results` keyword upgrade that would manufacture a value event out of compliance boilerplate.
Only `AMBIGUOUS_RULES` — "Scheme of Arrangement", "Outcome of Board Meeting", "Acquisition" —
lets the text re-tier the verdict. Ambiguity is keyed on the *rule* that matched, not the event
type it produces, because "Board Meeting Intimation" and "Outcome of Board Meeting" share a
type but not a reliability.

### The calibration case

An in-principle approval to merge two **wholly-owned step-down subsidiaries** into the parent's
material WOS is Tier C: no economic interest changes hands, nothing leaves the consolidation
boundary, zero impact on consolidated revenue/EBITDA/cash/order book.

What makes it hard is that the exchange files it under "Scheme of Arrangement", which on its own
maps to a Tier A demerger — so the suppressor has to override the exchange's own code. It is
asserted end-to-end from the recorded payloads (both exchanges, different wording) in
`tests/test_pipeline_layer2.py` and again in CI.

The mirror-image failure is worse and is guarded too: a genuine third-party acquisition also
says "wholly-owned" ("...pursuant to which Alpha will become a wholly-owned subsidiary"). The
suppressor therefore requires a merger/scheme *context* alongside the wholly-owned signal, and
stands down when third-party deal markers appear. When both readings are live the filing
resolves **upward** to Tier A and is flagged — a missed acquisition costs far more than one
extra row to review.

### What this layer does not do

- **No magnitude.** "Order win" says nothing about ₹5 crore vs ₹5,000 crore. A Tier A label is
  a *candidate*, not a signal.
- **Coverage is unproven on live data.** The fixture day classifies with zero unknowns, but
  that is 12 rows chosen to exercise specific paths. The real `unknown_rate` on a full market
  day is unmeasured — section 4 of the Layer 2 notebook is how you measure it.
- **Body text is often absent.** Where the substance is in an attached PDF the classifier sees
  only the headline; `attachment_url` is captured for the second pass to fetch.
- **Tier B is undifferentiated.** "Material only if it contains new numbers" needs the PDF read.
- **Confidence is assigned, not calibrated.** 0.90 and 0.60 are engineering judgements, not
  measured hit rates. Layer 6 is where they get tested.

## Layer 3 — materiality scoring

```
score = sign(direction) * clamp(base_weight * magnitude * surprise * reliability, 0, 100)
```

`score_all(classified, store, weights)` (`scanner/score/`) produces a signed score in
[-100, +100], a confidence, and a rationale that **states the numbers it used**. Every score
carries its arithmetic on `Score.components`, so a disputed number can be traced rather than
re-derived.

### Why this layer exists

Layer 2 says "order win". That is not a signal. The same ₹4,250 crore order:

| Company | Annual revenue | Order / revenue | Score |
|---------|---------------:|----------------:|------:|
| RELIANCE | ₹10,05,000 cr | 0.4% | **+13** |
| LT | ₹2,46,000 cr | 1.7% | **+25** |
| SMALLCAP | ₹760 cr | 559% | **+100** |

Identical text, identical Tier A `order_win` label, scores from 13 to 100.

### Magnitude bases

| Event | Sized against |
|-------|---------------|
| order win / loss | annual revenue, blended with order book where tracked |
| M&A, capex, debt | market cap |
| fundraise | explicit dilution %, else raise / market cap |
| pledge, promoter stake | change in percentage points |
| rating action | notch delta, ×1.35 if it crosses the investment-grade boundary |
| auditor, management, regulatory | no ratio — severity is not proportional to company size |

### Missing fundamentals are reported, never assumed

The direct analogue of Layer 1's "a fetch failure is never no-events":

- A basis applies but the denominator is absent → the multiplier is an explicit
  `MAGNITUDE_UNKNOWN` (**0.7**, deliberately below 1.0 so an unsized event ranks *below* an
  equivalent one we could size), confidence is multiplied by 0.6, and `magnitude_known=False`
  with `"magnitude unknown"` in `Score.notes`.
- An event with no ratio basis at all is *not* marked unknown — nothing was missing.
- `score_summary()` reports `magnitude_unknown_rate`. A high rate means the scores are mostly
  base weights wearing a magnitude costume, and the fix is fundamentals coverage, not weights.

Same discipline on currency: a USD figure is left **unconverted** unless `scoring.usd_inr` is
set, because guessing the rate would silently set the magnitude the score rests on. Reading
USD as INR understates by ~83x.

### Direction

`+1 / -1 / 0`, from event type plus text cues — the same exchange category covers pledge
*creation* (negative) and *release* (positive), resignation and appointment, shutdown and
restart. Ambiguous (0) is a real answer: a fundraise is dilution *and* growth capital, so it
scores 0 and shows as directionally unresolved rather than being suppressed. Conflicting cues
also resolve to ambiguous instead of picking a side.

Tier C and `UNKNOWN` score exactly 0 and never enter the ranked feed.

### Fundamentals input

A Screener.in CSV export at `scoring.fundamentals_csv` (default `data/fundamentals.csv`).
Headers are matched through an alias table, so "Sales"/"Revenue", "Operating Profit"/"EBITDA",
"Cash from Operations"/"CFO" all load. Blank cells stay `None`, never 0.0 — an unknown revenue
and a revenue of zero are different facts and only one is a valid denominator. A missing file
logs a warning and yields an empty store; the pipeline still runs and reports every magnitude
as unknown.

### This layer is not calibrated

Base weights, curve breakpoints and the 1.2× surprise multiplier are engineering judgement.
The ordering is plausible; whether it is *predictive* is unknown until Layer 6 runs an event
study. Specific known weaknesses:

- **Amount extraction is a heuristic** — the largest rupee figure in the text. Wrong when a
  filing quotes a bigger unrelated number (total project cost, cumulative order book). The
  extracted value is echoed in every rationale so errors are visible.
- **Surprise is a placeholder.** Real surprise needs consensus estimates, which this pipeline
  has no source for. What exists is a keyword cue worth a fixed 1.2×.
- **Results scoring is thin.** CFO/EBITDA is available on `Fundamentals`, but results filings
  put the numbers in an attached PDF that nothing parses yet, so a results event scores on
  base weight alone.
- **Fundamentals go stale.** A CSV export carries no as-of date, and a six-month-old market
  cap silently misprices every ratio computed against it.

## Layers 4 & 5 — watchlist matching and the report

`run_pipeline(config, from_date, to_date)` (`scanner/pipeline.py`) wires every built layer
together, so the CLI, the notebooks and the replay script all take one path.

### The watchlist trap

**BSE announcements carry a scrip code and no NSE symbol.** A watchlist of symbols matched
naively against `nse_symbol` silently drops every BSE filing — and BSE is the source with the
richer category codes, so those are the rows most worth keeping.

Matching therefore works on three keys and cross-references the fundamentals file, which
already maps symbol ↔ ISIN ↔ scrip code onto one company. A watchlist entry of `RELIANCE`
matches a BSE row identified only as scrip `500325`. Config entries are classified by shape,
so you can mix `RELIANCE`, `INE002A01018` and `500325` freely.

Entries the fundamentals file has never heard of are reported (`unresolved_watchlist`), because
a typo'd or delisted ticker otherwise just looks like a quiet day.

Ranking is by `|score|`, so direction does not affect position — a −70 outranks a +40. The feed
is a triage queue ordered by how much a filing might move the stock, not by whether it is good
news. Tier C and unjudged rows never enter either section; they are counted in `suppressed` so
the report can state what it dropped.

### The report

`report_<date>.md`, `feed_<date>.json`, `feed_<date>.csv` in the output directory.

Three rules the markdown follows:

1. **Coverage before content.** If a source failed, the `⚠ INCOMPLETE COVERAGE` warning is the
   first thing in the file, the filename gains `_INCOMPLETE`, and `manifest.coverage_complete`
   is `false`. A short feed on a broken day must never read like a quiet market. A genuinely
   quiet day says so explicitly instead.
2. **Never a bare number.** Every row carries its one-line reason, and unsized rows are marked
   `_(unsized)_` so a score is not mistaken for a measurement it is not.
3. **Say what was dropped.** The suppressed count, unknown rate and unsized rate are part of
   the report, not hidden diagnostics.

Row format follows the brief: ticker · event_type · tier · signed score · direction · rationale
· source link. The headline is deliberately **not** in the markdown table — it lives in the
JSON and CSV, so a consumer that needs the original wording has it without the table becoming
unreadable.

The footer states that scores are uncalibrated, and `manifest.scores_calibrated` is `false` —
in the data, not only the prose.

### Not built

The optional dashboard. The JSON/CSV feed is the input for one.

## Config

All tunables live in `config/config.yaml` — source toggles, timeouts, pagination limits,
output directory, watchlist, and the Layer 3 `scoring:` section (base weights per event type,
tier fallbacks, `magnitude_unknown`, `fundamentals_csv`, optional `usd_inr`). Nothing tunable
is hard-coded. Keys belonging to layers that do not exist yet round-trip untouched via
`Config.extra`. An unknown event-type or tier name in `scoring:` degrades that one weight with
a warning rather than reverting the whole section.

## Tests

```
python -m pytest tests -q
```

363 tests, fully offline — the adapters are driven by recorded exchange payloads in
`tests/fixtures/`, so the suite never touches the network. Coverage is weighted toward the
failure modes: proxy denials, HTML error pages served with HTTP 200, expired NSE cookies,
mid-pagination timeouts, renamed fields, and the holiday-vs-outage distinction.

CI (`.github/workflows/tests.yml`) runs the suite on Linux and Windows across Python 3.11
and 3.13, and additionally re-runs it on Windows with `PYTHONIOENCODING=cp1252` and
`PYTHONUTF8=0` — so an I/O call that skips `scanner/utils/io.py` and reintroduces the
cp1252 crash fails in CI rather than on a user's machine. A second job replays the
recorded payloads end-to-end and asserts both that a healthy run is `complete` with zero
unparsed rows, and that a dead source produces an `_INCOMPLETE` snapshot.

The fixtures include the **wholly-owned step-down subsidiary merger** calibration case. Layer 1
asserts the phrases marking it as an internal reorganisation survive normalisation; Layer 2
asserts it lands in Tier C from both exchanges, driven from the raw payloads
(`tests/test_pipeline_layer2.py`).

## Engineering constraints

- `encoding="utf-8"` on every read and write, funnelled through `scanner/utils/io.py`
  (avoids the Windows cp1252 crash on ₹ and curly quotes). CSV writes use `newline=""`.
- IST is a fixed `+05:30` offset rather than `zoneinfo`, since Windows/Anaconda installs
  often lack `tzdata`.
- `.py` is authoritative; `.ipynb` is for exploration and imports the same modules.

## Layer 6 — the event study

`run_event_study(scored, prices)` (`scanner/backtest/`). For Tier A events, compute cumulative
abnormal return over a [-1, +5] **trading-day** window and rank-correlate the score against the
realised move.

```
AR_t = r_stock,t − beta · r_benchmark,t       (beta = 1 unless estimated)
CAR  = Σ AR_t over the window
```

### Built to make a weak result visible, not quotable

- **Permutation test, not a t-approximation.** The p-value is the fraction of random
  re-pairings at least as extreme as the observed correlation — no distributional assumption,
  and the seed is fixed so a reported p-value is reproducible. No scipy dependency.
- **`n` is reported everywhere.** Below 30 paired observations the verdict says
  *"nothing can be concluded… this run validates the plumbing, not the model."*
- **Excluded events are counted with reasons** (`no_price_series`, `window_incomplete`,
  `no_prediction`, …). A study that silently drops two thirds of its sample is not a study.
- **An incomplete window is dropped, not truncated** — a 3-day CAR is not comparable to a
  7-day one.
- **Post-close filings roll to the next session.** A disclosure at 18:22 IST cannot have moved
  that day's close. Getting this wrong measures the announcement-day return *before* the news
  was public, which is an efficient way to manufacture a fake edge.
- **Market-adjusted (beta = 1) by default.** On a small sample an estimated beta adds noise;
  `estimate_beta: true` is available and the model used is recorded on the result.

The suite verifies the study in **both** directions: it reports no edge on random-walk prices,
*and* detects a planted effect (rho > 0.8) when one is really there. A backtest that always
says "no edge" would pass a one-sided check while being useless.

### Price input

Long-format CSV at `backtest.prices_csv` (default `data/prices.csv`): `date,symbol,close`, with
the benchmark under its own symbol (`NIFTY`). Populate from NSE bhavcopy. A missing file logs a
warning and the study reports that it could not run — no traceback, no fabricated result.

### Known biases — all pointing the same way

No sector benchmark (a sector-wide move reads as company-specific abnormal return); no
confounding-event control (two filings in one week share an overlapping CAR and are counted
twice); survivorship and thin-trading effects unhandled; permutation p-values assume
exchangeability, but event-window returns cluster in time; only one window, no robustness check
across [-1,+1] / [0,+10].

Every one of these biases favours **finding edge that is not there**. A null result from this
layer is therefore more trustworthy than a positive one.

## Current status of the model itself

The pipeline is built and tested. **The scoring is still an untested hypothesis** — the event
study has only ever run against synthetic random-walk prices, where it correctly reports no
relationship. Nobody has yet run it on real bhavcopy data over real history, which is the only
thing that would justify acting on a score.

To get an actual answer: build `data/prices.csv` from bhavcopy, ingest and score several months
of announcements, then run `--backtest`. Expect to need a few hundred events. And if you tune
the Layer 3 weights until the correlation looks good, the correlation stops meaning anything —
split the history and report out of sample.

## Not built

- The optional **LLM second-pass classifier** behind a config flag (`scanner/classify/` is
  rules-only). Its job would be the `needs_review` population, and the brief requires prompting
  it to down-classify internal reorganisations of wholly-owned entities.
- The optional **dashboard** (score distribution, top movers). The JSON/CSV feed is its input.
- **RSS / news sources** from the brief's source list, and Screener fetching (fundamentals are
  read from a CSV export you provide).
- **PDF text extraction.** Where a filing's substance is in the attachment, Layer 2 sees only
  the headline and Layer 3 finds no numbers. `attachment_url` is captured for it.
