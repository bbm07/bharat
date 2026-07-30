# bharat — Indian Equity Value-Event Scanner

Scans Indian listed-company disclosures and surfaces the **value events** — announcements
that plausibly move the stock — while suppressing procedural/compliance noise.

## Status

| Layer | Scope | State |
|-------|-------------------------------------------|-------------|
| 1 | Data ingestion (BSE + NSE announcements) | **built** |
| 2 | Event classifier (`event_type` + tier) | **built** (rules; LLM pass pending) |
| 3 | Materiality scoring vs fundamentals | not started |
| 4 | Watchlist match + ranking | not started |
| 5 | Markdown / JSON / CSV feed + dashboard | not started |
| 6 | Event-study backtest (CAR validation) | not started |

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

# a range, one source, no files written
python -m scanner.cli --from 2026-07-01 --to 2026-07-29 --source bse --dry-run

# offline demo: recorded payloads through the real pipeline
python scripts/replay_fixtures.py
python scripts/replay_fixtures.py --classify     # + Layer 2 verdicts
python scripts/replay_fixtures.py --fail-nse     # shows graceful degradation
```

Exit code is **0** for a complete run and **1** for an incomplete one, so a scheduled
job surfaces a gap instead of recording an empty day.

Notebooks (`notebooks/01_layer1_ingestion.ipynb`, `notebooks/02_layer2_classifier.ipynb`) are
exploration only. They import the same modules as the CLI; nothing is reimplemented there.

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

## Config

All tunables live in `config/config.yaml` — source toggles, timeouts, pagination limits,
output directory, watchlist. Nothing tunable is hard-coded. Keys belonging to later layers
(tier weights, the LLM flag) can be added now and round-trip untouched via `Config.extra`.

## Tests

```
python -m pytest tests -q
```

168 tests, fully offline — the adapters are driven by recorded exchange payloads in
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

## Next: Layer 3

Wire magnitude to Screener fundamentals and emit the signed score in [-100, +100]:

- order win: `order_value / annual_revenue` and `/ market_cap`, folding in book-to-bill and
  OB/revenue where the stock is tracked
- M&A and capex: `deal_value / market_cap`
- fundraising: dilution % of equity
- pledge: change in pledged % of promoter holding
- rating: notch delta plus any investment-grade boundary crossing
- results: surprise vs consensus where available, else YoY/QoQ on revenue, EBITDA margin, PAT
  and **CFO/EBITDA** as the quality discriminator

Direction (+1/−1/0) belongs there too, not in Layer 2.
