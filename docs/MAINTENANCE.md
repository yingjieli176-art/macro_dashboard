# Macro Dashboard: maintenance and safe optimization plan

> Current release: `V1.0`. All current features are retained; no historical rollback. This document is
> for maintainers. Do **not** treat a green CI build as proof that Streamlit
> Cloud has deployed it; check the chart build label and Cloud logs separately.

## Runtime boundaries

| Source | Responsibility | Reliability rule |
| --- | --- | --- |
| `app.py` | 21-chart layout, Streamlit widgets/fragments, rendering recovery, market overview | Only the main Streamlit script creates widgets; keep chart controls fragment-local |
| `data.py` | FRED, NY Fed, Treasury, market/news clients | Cache **observed** values; label missing and stale data, never fake market observations |
| `macro_platform/chart_axes.py` | Plotly date ranges, multi-axis fallback | A zoom must refit visible samples, never silently revert to full-range Y |
| `macro_platform/echarts_axes.py` | Native ECharts time slider and independently rescaled axes | Preserve real observation timestamps and null gaps; keep `filterMode: filter` |
| `macro_platform/hk_liquidity.py` | HKMA/HKAB funding, monetary and Hong Kong overlays | Build charts 6/7 independently if other overlays fail |
| `macro_platform/treasury_cash.py` | DTS TGA closing-balance row parsing | 2022+ **TGA Closing Balance** is the named closing amount in `open_today_bal`; arbitrary opening-balance rows are **not** substitutes |
| `data_snapshots/` | Verified last-good observations for cold start | Retain provenance/coverage end; no fabricated or forward-dated records |

## Production source update jobs (KEEP automatic)

The current data-only jobs intentionally run on a schedule and should not be
disabled as part of legacy migration cleanup:

- `update-hkma-daily-snapshot.yml`: Hong Kong daily banking liquidity / HIBOR snapshot
- `update-hkma-snapshot.yml`: HKMA monthly monetary snapshot
- `update-hkma-base-rate-history.yml`: official Hong Kong base rate history
- `update-hk-market-daily.yml`: market daily price history
- `update-copper-snapshot.yml`: verified copper sources
- `sync-fred-verified-cache.yml`: official US rates backup
- `sync-tga-official-snapshot.yml`: official US Treasury daily cash closing balance
- `update-vixeq-snapshot.yml`: Cboe VIXEQ official history
- `update-correlation-snapshot.yml`: Cboe COR1M / COR3M official daily closes
- `source-freshness-audit.yml`: read-only field-level freshness audit and Actions artifact

The r51 collectors preserve last-good per-field history, use original activity
dates and never use fetch timestamps as observation dates. Copper uses the CME
official total in short tons converted to metric tonnes; HKAB's current dated
HIBOR pair supplements the HKMA bulletin. C&SD table 340-45012 currently has
Q/Y records, so the money-supply backup uses the underlying HKMA monthly API
and retained monthly history. It never manufactures monthly points from quarters.
The HKMA monthly collector validates critical monetary fields independently
from optional HIBOR/FX coverage. Data publishers share `scripts/push_snapshot.sh`
for non-force, bounded rebase/push retries; jobs writing the HKMA monetary JSON
share a concurrency group. The HSTECH job publishes data only.
All historical workflows that stage runtime code are manual-only, including
USD/HKD wiring and copper integration. Data snapshot updates must never trigger
old code-wiring migrations. A repository-wide guard checks every workflow.

Data-only jobs may commit **snapshot JSON only**. Review any workflow that
edits `app.py`, `data.py`, or `macro_platform/` as a code migration requiring a
PR and regression tests. Historical one-shot workflow patchers are manual
recovery only; they must never run by schedule or automatically on source
updates. Avoid dispatching them against today's stable app unless their patch
has been updated and reviewed.

## Checks before merging a feature or cleanup

1. Run `Viewport Y-axis regression` including Streamlit startup, the real
   Treasury snapshot cold-start test, 5Y/1Y/6M/3M/1M selection and three-axis
   ECharts fallback cases.
2. Confirm Chart 4's Net Liquidity **cannot** calculate today's value from a
   stale TGA or stale ON RRP. Existing component age limits are important.
3. Confirm charts 6 and 7 remain visible from verified HKMA/HKAB data if an
   unrelated overlay provider fails.
4. Confirm the deployed build fingerprint and observe at least one slider
   change for both a US and Hong Kong chart. A successful GitHub job is **not**
   equivalent to a successful interactive browser render.
5. Keep provider outage notes visible rather than substituting invented
   values or artificially updating source timestamps.

## Performance work: recommended order (not yet benchmarked)

The r39 audit fixes keep widget keys, modes, defaults, chart order and date
selectors unchanged. Completed charts now fill their reserved containers on
the main thread as workers finish. HKMA banking/funding reuse their prebuilt
figures. Peer Asian quote providers run concurrently, retaining deterministic
precedence for equal timestamps. Full five-year HK daily observations are
retained; no price extrema are discarded to speed up rendering.

FRED snapshots return immediately and queue a single-flight refresh once their
fetch age exceeds one hour, rather than suppressing refreshes for 84 hours.
The source cache still has its existing hourly TTL; a completed background
refresh becomes visible on the next source-cache refresh. Observation dates
remain original and dated cached observations are never represented as live.

Daily market bars are accepted only after completion in their source market
timezone. HK Raw history is migrated from Yahoo quote.close, with explicit
price_basis=raw_close; legacy adjusted history must not be mixed with new raw
closes. The PR's raw-history CI job supplies a verified snapshot artifact for
review. Scheduled source jobs remain automatic. FRED jobs additionally publish
per-series status/coverage in their Actions summary and a JSON artifact; green
CI can still accompany explicitly reported partial coverage.

The largest avoidable costs should be measured, not guessed. Use separate
timings for (a) cold Streamlit Cloud wake-up, (b) warm page rerun, (c) single
chart window/mode change and (d) slow/failing external data providers.
Measure across several runs, with all 21 chart sections present, and compare medians
and high-percentile wall times before accepting an optimization.

1. **First priority — measure chart construction and figure serialization.**
   `_build_macro_figures_parallel()` prepares the shared numeric figure bundle, publishes ready
   sections immediately, and serializes
   several full five-year traces. Profile the worker completion times,
   Streamlit payload size and browser-side ECharts initialization. Only then
   consider further serialization optimizations. This requires browser
   regression tests because dynamic X/Y behavior is fragile.
2. **Second — contain provider latency.** Compare cold/last-good snapshot
   reads to remote requests; preserve the existing 3–5 minute figure cache
   and hourly source cache semantics. Do not add a blocking live request to
   each radio/slider interaction.
3. **Third — reduce duplicate client conversion.** Unify common Plotly /
   native option conversion behind tested pure functions **without changing**
   null handling, the right-axis scale or multi-series units. A fallback to
   Plotly is a degraded mode, not confirmation that dynamic Y works.
4. **Fourth — split oversized source modules incrementally.** `app.py` is
   large and combines quote clients, CSS, view composition and chart builders.
   Extract one well-tested, UI-free module per PR (prefer pure computations
   first); leave widget keys, Streamlit fragments and URL/session state stable.
5. **Fifth — review background tasks.** The Eastmoney news background updater
   starts a daemon thread. Review its lifecycle and cloud resource usage
   only with instrumentation, since replacing it can change freshness.

Any measured optimization must be compared on the same source snapshots and
the same 5Y/1Y/6M/3M/1M viewports. **Never reduce the number of actual market
observations solely to make an axis faster.**



## Consolidated runtime update (r40)

Market overview, watchlist and all thirteen charts share a bounded completion loop,
with their original containers, time-range widget keys and layout order preserved.
Ready charts do not wait for slow quote sources. The initial wait budget is eight
seconds; unfinished workers cannot extend that wait by executor shutdown. Two-second
completion polling checks local metadata only, replacing late successful data and
updated FRED snapshots without making periodic quote requests.

Public HTTP concurrency is capped at eight per process. Reusable worker pools bound
queued work and coalesce matching in-flight tasks across sessions. Budgets limit
retry chains and time spent waiting; Python threads cannot forcibly terminate an
already-running request, so connection/read timeouts remain necessary. Cache release
closes worker pools and signals periodic news workers to exit.

FRED getters use one revision-aware source cache, rather than nested hour-long
wrappers. Changed snapshot files and successful in-memory refreshes become visible
without manual cache clearing. Missing sources return explicit unavailable frames
while a deduplicated background job fetches genuine observations. Empty plots never
enter the five-minute success cache. All four HK plots share one successful bundle cache. Market overlays retain
original HKD prices and index levels; metals and crypto retain their original
price units. The Rebased 100 display, its controls and mode caches are removed.
All charts use the same rendering/recovery engine, retaining independent fragments.
Direct production dependencies are pinned to the versions verified by the suite.

Acceptance covers startup without remote sources, chart-before-quote completion,
bounded waits, source recovery without cache clearing, cache-release lifecycle,
shared worker limits, exact HK raw closes and independent price/index axes, time-range controls,
and the complete test suite. Actions collects every available FRED series with its
actual coverage and failure status; failed downloads cannot manufacture observations
or overwrite last-good values. A green test run is not evidence that all data sources
are current or that a particular user's network route is available.

## FRED observation admission (r43)

Live refreshes and offline collectors share `macro_platform/fred_observations.py`.
They reject future UTC observation dates, nonfinite values and implausible policy
rates before replacing backups; live CSV responses must identify the requested
series. Disk readers apply the same checks. Invalid responses preserve last-good
observations and continue to the next source. Missing points remain missing.
Live memory and its persisted copy share a fetch timestamp; the live copy wins
an exact tie so a successful recovery is not mislabeled as a stale disk fallback.

## V1.0 consolidation

The public version is reset to V1.0 without reverting features or source histories.
Stable runtime chart identities are derived from dashboard_layout.py, while display
numbers remain independent. The dispatcher, job creation and result collection
share that registry rather than maintaining parallel numeric dictionaries.

Nine completed one-time migrations and their nine manual workflows have been
removed after checking that no runtime, active collector or remaining workflow
references them. They remain recoverable in Git history. All scheduled source
collectors, publication safeguards and original data snapshots are retained.

Test function extraction is centralized in tests/app_test_helpers.py. Source ASTs
are revision-cached and copied before removing decorators to prevent cross-test
contamination. Valid market/calendar/cache/renderer assertions remain; the obsolete
watchlist UI test is removed, and retired-result handling is tested as an ignored
callback. Dispatch tests exercise the selected renderer rather than matching an
implementation dictionary's text.

The complete unit/application suite now runs once in the `regression` job of
`Dashboard regression`, independently of live-source availability. The temporary
Japan feature-specific suite is folded into it. Browser, source transport and
restoration checks remain separate. Automated snapshot-only pushes no longer
launch the expensive full browser/restoration matrix; scheduled collectors and
source-date audits still validate and publish those observations. Snapshot
changes proposed in a pull request remain covered by the regression workflow.


## Japan holdings split (2026-11-12)

Display chart 11 keeps carry, FX volatility and BOJ policy. Its nine TIC/institutional
holdings and hedging curves move to independent chart 12, with four separate unit
axes and its own time controls. Later display charts shift by one (22 charts total).
The original observation values, dates, disclosures and automatic collectors are retained.
The 2026-11-11 V1.0 archive remains an unchanged historical baseline.


## Saxo USD/JPY three-month implied volatility (2026-11-12)

Chart 11 adds Saxo's USDJPY three-month ATM implied volatility on a dedicated
annualized-percent axis. It is explicitly labelled Saxo, not Bloomberg USDJPYV3M.
The initial observed quote is 7.27%, published 2026-11-11 12:30 UTC; no prior
history is inferred from the change column or created by interpolation.
`update-jpy-implied-vol.yml` checks the public report on weekdays at 13:17,
16:17 and 20:17 UTC, validates the ATM section, pair, tenor and report timestamp,
and atomically appends genuine observations to `jpy_3m_atm_saxo.json`.
Unchanged reports preserve original timestamps; failed or older reports cannot
overwrite last-good history. The regular freshness audit checks actual dates.

### SPX dealer GEX

Chart 5 uses the SqueezeMetrics public DIX.csv gex column, with original session dates and signed dollar values. Display divides dollars by 1e9, on an independent GEX axis. The provider's per-SPX-point convention is retained; do not relabel it as per-1%-move gamma. The estimate depends on modeled dealer inventory. The scheduled update-dealer-gamma workflow refreshes the dated snapshot only, retains earlier history and refuses invalid or regressing files. Native chart fallback keys include the series/axis structure so removed axes cannot survive a structural change.

### MOVE bond volatility

Chart 4 adds ICE BofA MOVE on an independent index-point axis. Yahoo ^MOVE completed raw daily closes are retained (no adjusted data, no unfinished bar or filled holiday). Its current longName metadata is incorrect; the dated ^MOVE series was checked against MOVE closes published by EODData and Fidelity (2026-11-10: 92.43). The index definition is ICE's MOVE product page. update-move-index refreshes the saved five-year series independently, retaining prior history on failures. Latest dates may differ between MOVE and equity indices.


## Three-hour refresh and watchdog (2026-12-29)

`dashboard-refresh.yml` starts at Beijing time 00:17, 03:17, ..., 21:17. The watchdog is separate and checks the actual Actions run list hourly at :47 UTC/Beijing time. It allows a 20-minute scheduler grace period and a 15-minute early manual-run tolerance, never queues recovery while a refresh is active, and verifies the registration of a dispatched replacement. A completed but failed collector run is not a missing trigger; inspect the source audit and actual observation dates. No data is estimated. `ops/refresh-request.json` is a narrowly scoped external recovery marker: only an authorized supervisor may update it after checking the actual run list and confirming no active run; the ordinary snapshot publishers never edit it. The platform cannot guarantee exact execution during outages.
