# ATLAS Dashboard Integrity Audit & Recovery

Date: 2026-12-16
Scope: `AtlasTrading-Git` Streamlit dashboard, specialist execution path, neural scene telemetry, local shared API connectivity.

## Executive result

- The dashboard at `127.0.0.1:8501` is the `AtlasTrading-Git` Streamlit app (launcher PID 12996, worker PID 7520).
- The 8501 worker started on 2026-12-15 21:50 local time. The current source was modified on 2026-12-16 04:55-04:56 local time. The existing worker therefore still serves the pre-change Python modules; it was deliberately not restarted.
- The 15 specialists exist as deterministic in-process evaluators. They are instantiated and run synchronously by `analyze_candles()` on a successful scan; they are not 15 independent background processes or persistent LLM workers. Continuous scanning is an optional UI toggle and defaults OFF.
- The pre-recovery dashboard pipeline made multiple auxiliary derivatives/risk endpoints hard prerequisites before calling `analyze_candles()`. An outage in any one of these endpoints could prevent all 15 specialists from running even when valid candles were available.
- Static dashboard counters displayed `15` without distinguishing registered roster size from latest scan reports.

## Verified architecture

`atlas/agents/specialists.py` defines the 15 specialist classes and `build_default_agents()` returns the fixed roster. `atlas/analysis/engine.py::analyze_candles()` validates candles, instantiates the 15 specialists, validates each returned `AgentResult`, measures per-agent execution time, records failed specialist names, performs consensus/independence/adjudication, and appends the audit-backed snapshot to `runtime/decision_history.sqlite3`.

A successful engine run records exactly 15 specialist results and per-agent execution timings. The unit test suite confirms the 15-result path. This proves the synchronous engine path works under test inputs; it does not prove that the 8501 browser session completed a fresh live-market scan.

## Root causes and repairs

### 1. Auxiliary feed coupling blocked the entire specialist run

Before repair, the dashboard fetched current derivatives metrics, historical OI, position tiers, and contract metadata before calling `analyze_candles()`. The current derivatives method itself requires funding, open interest, order book, and liquidation endpoints to all return acceptable data. A failure in a derivative or risk metadata endpoint aborted the scan before any specialist could execute.

Repair in `app.py`:
- Confirmed candles remain mandatory and continue through the existing data-quality gate.
- Current derivatives metrics, historical OI, funding history, sentiment, position tiers, contract metadata, and mark price are now handled as independent/auxiliary evidence with explicit errors.
- Missing derivative evidence is omitted from the context; dependent specialists can return HOLD with missing-evidence reasons while the remaining specialists still execute.
- Missing tier/contract/mark evidence leaves position risk unavailable. No default tier, synthetic mark price, or risk authorization is introduced.
- The dashboard surfaces degraded auxiliary evidence after the scan.

### 2. Registered roster was visually conflated with active execution

Repair in `app.py`:
- Replaced static `15` display in agent summary metrics with the actual latest specialist report count (`N/15`) or `NOT RUN`.
- Roster size is no longer presented as proof of a completed run.

### 3. Specialist exception details were hidden

Repair in `atlas/analysis/engine.py` and `atlas/ui/neural_scene.py`:
- A failed specialist result now includes exception class and a bounded diagnostic message, and remains a fail-closed VETO.
- 3D neural payload now carries failed specialist identities/count separately from ordinary veto counts.
- Neural panel displays execution failures and node details distinguish FAILED from RETURNED.

### 4. Test writes could reach the operator journal

The first targeted pytest run was inadvertently launched with the repository as its working directory. Nine fixture-based test invocations appended rows 6634-6642 to `runtime/decision_history.sqlite3` between 2026-12-16T01:22:47Z and 01:22:58Z. These are fixture records for BTC-USDT-SWAP / 15m candles dated 2026-01-01, not market observations. The journal has immutable update/delete triggers; these rows were not deleted or rewritten. Full disclosure is recorded in `backups/pre_dashboard_integrity_audit_20261216_045154/QA_JOURNAL_NOTE.md`.

Prevention:
- Added an autouse test fixture in `tests/test_analysis_engine.py` that redirects all test snapshots to `tmp_path/decision_history.sqlite3`.
- Verified that running this test module from the repository root leaves the operator journal row count unchanged at 6642.
- All subsequent full-suite runs used a sanitized isolated copy.

## Runtime evidence

| Item | Observed state |
|---|---|
| Original dashboard :8501 | HTTP `/_stcore/health` = 200; PID 7520; old loaded code; not restarted |
| Staging dashboard :8502 | HTTP `/_stcore/health` = 200; PID 17676; launched from current source |
| Shared API :8766 | `/api/v1/health` = 200; `/api/v1/system/safety` = 401 Unauthorized |
| Shared API safety | Not verified through authenticated endpoint; dashboard must remain UNKNOWN/FAIL-CLOSED |
| Live browser QA | Not yet completed; no browser screenshot or successful real-market run is claimed |
| Trading safety | DRY_RUN=true and LIVE_TRADING_ENABLED=false explicitly set for staging; no order route added or enabled |

The staging dashboard is isolated from the operator journal by running with working directory `C:\Users\Public\atlas_dashboard_stage_20261216`. It is available at `http://127.0.0.1:8502`.

## Verification

- Targeted agent/engine/neural regression suite: 50 passed.
- Full suite on sanitized isolated copy after code changes: 872 passed in 26.54s.
- Final full suite after test-journal isolation fixture: 872 passed in 25.91s.
- `compileall`: passed.
- Ruff check: passed.
- `git diff --check`: passed (only existing LF/CRLF working-copy warnings).
- Operator journal row count after isolated regression: 6642 (unchanged).

## Remaining gates

1. Open staging dashboard `http://127.0.0.1:8502` in a browser and run one fresh specialist scan. Verify the displayed `N/15`, failure count, feed warnings, per-agent evidence, and decision state against the staging journal.
2. Inspect any actual OKX endpoint failures shown by the staging scan. This audit did not assert a live provider outage because the browser session has not yet triggered the scan.
3. Resolve authenticated Shared API safety access; HTTP 401 means safety must remain UNKNOWN, not assumed false.
4. Perform desktop/Android visual QA and capture screenshots only after a real browser session.
5. Keep :8501 unchanged until staging acceptance. Production restart is a separate deployment step; no restart, commit, push, reset, clean, stash, or data deletion was performed.
6. The current 15 roles are deterministic synchronous specialists. If the product requirement is 15 autonomous, continuously running LLM agents, that is a separate architecture project and must not be implied by the present roster.
