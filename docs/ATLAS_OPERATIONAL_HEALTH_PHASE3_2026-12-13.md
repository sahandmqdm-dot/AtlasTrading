# Atlas Operational Health — Phase 3

Date: 2026-12-13
Workspace: `F:\TradingProjects\AtlasTrading-Git`

## Objective

Separate service reachability from actual operational readiness. A responding HTTP health endpoint must not make the platform appear fully ready while data quality, specialist runtime, risk gate, or paper execution are untracked or unavailable.

## Runtime services verified

- Atlas Shared API: `127.0.0.1:8766`, listener PID `33936`.
- Atlas Streamlit dashboard: `127.0.0.1:8501`, verified by `/_stcore/health` returning `200/ok`; launcher PID `25224`, listener PID `22848`.
- APEX health endpoint: `127.0.0.1:8787/health`, reports `ok`.
- ChartAnalyzer health endpoint: `127.0.0.1:8010/api/v1/health`, reports `ok`.
- APEX collector: `READY`; latest status `ACCEPTED`; PIT store `CONNECTED_READ_ONLY`; observed snapshot count during verification: `2894`.
- Atlas safety: `DRY_RUN=true`, `LIVE_TRADING_ENABLED=false`, no execution authorization or order routes.

## Engineering changes

Updated `atlas/api/platform_health.py`:
- Added separate `service_status` and `operational_readiness`.
- `overall_status` is now `DEGRADED` when services are reachable but required operational evidence is missing.
- Added explicit `operational_blockers`.
- Current blockers are:
  - `DATA_QUALITY_NOT_CERTIFIED`
  - `SPECIALIST_RUNTIME_NOT_TRACKED`
  - `RISK_GATE_NOT_CERTIFIED`
  - `PAPER_EXECUTION_NOT_READY`

Updated `tests/test_shared_api.py` with a regression test proving all HTTP services can be ONLINE while overall operational status remains DEGRADED.

Corrected Windows lifecycle script paths in `docs/SHARED_API.md`.

## Validation

- Focused API/account test set: **39 passed**.
- Full Atlas test suite: **685 passed in 17.01s**.
- Ruff: passed.
- Compileall: passed.
- `git diff --check`: passed; only pre-existing line-ending conversion warnings were emitted.
- Direct execution of the updated health aggregator produced:
  - `service_status=ONLINE`
  - `overall_status=DEGRADED`
  - `operational_readiness=BLOCKED`
  - the four blockers listed above.

## Runtime activation status

- The new health logic is validated on disk.
- The currently running API process PID `33936` still has the prior module loaded. The live API endpoint therefore requires a controlled restart before the new degraded readiness state appears in the dashboard.
- No restart of PID `33936` was performed in this phase; previous restart approval was specific to PID `32548`.
- Streamlit dashboard is currently running and health-checked.
- No private Nobitex probe was made. Nobitex credentials were not read.
- No orders, transfers, withdrawals, account mutations, Git commit, or Git push occurred.

## Operational decision

The three services are reachable, but Atlas platform readiness is **DEGRADED / BLOCKED** until data quality, specialist runtime telemetry, risk gate and paper execution telemetry are connected and verified. This is not a live-trading readiness certification.


## Controlled API restart — completed with user authorization

The user explicitly authorized restarting only the previously verified Atlas Shared API PID `33936`.

Pre-check:
- Port `8766` listener owner was exactly PID `33936`.
- Its command line was `python.exe -m atlas.api.app`.
- No other process was targeted.

Execution:
- `scripts/api-stop.ps1` verified and stopped PID `33936`.
- `scripts/api-start.ps1` started the updated API.
- New listener PID: `17596`.
- Binding remains `127.0.0.1:8766`.

Post-restart verification:
- `GET /api/v1/health`: HTTP 200, `dry_run=true`, `live_trading_enabled=false`.
- `GET /api/v1/platform/health`: HTTP 200, `service_status=ONLINE`, `overall_status=DEGRADED`, `operational_readiness=BLOCKED`.
- All four explicit operational blockers are visible in the live response.
- APEX and ChartAnalyzer health probes are ONLINE.
- Atlas Streamlit health remains `200/ok`.
- Nobitex status remains `CREDENTIALS_MISSING`; no private API probe was performed.

Only PID `33936` was restarted. No other service was restarted or stopped. No account action, order, Git commit, or Git push occurred.
