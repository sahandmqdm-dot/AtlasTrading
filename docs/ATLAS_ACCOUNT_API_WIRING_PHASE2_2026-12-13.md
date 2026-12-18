# Atlas Account API Wiring — Phase 2

Date: 2026-12-13
Workspace: `F:\TradingProjects\AtlasTrading-Git`
Scope: protected Nobitex account integration status endpoint; no private account probe.

## Delivered

- Added `GET /api/v1/account/nobitex/status` to the Atlas shared API.
- Endpoint requires the same bearer-token authorization as other protected API routes.
- It reports only whether both credential environment variables are present. It never returns credential values, instantiates the private adapter, fetches account data, or performs a private API request.
- Explicit state values distinguish `CREDENTIALS_MISSING` from `CREDENTIALS_CONFIGURED_PROBE_REQUIRED`.
- Response permanently reports account snapshot unavailable, `NON_ATOMIC_READ`, Futures risk not certified, execution unauthorized and no order routes.
- Updated `docs/SHARED_API.md`.
- Created pre-change backups under `backups\pre_account_api_wiring_20261213_191954`.

## Validation

- Targeted API/account tests: **38 passed**.
- Ruff on changed API and API tests: passed.
- `compileall` for `atlas.api` and `atlas.account`: passed.
- Full Atlas suite: **684 passed in 17.25s**.

## Runtime status

- Existing shared API at `127.0.0.1:8766` responded healthy.
- Existing safety endpoint confirmed `dry_run=true`, `live_trading_enabled=false`, `execution_authorized=false`, `order_routes_available=false`, `wallet_access=false`.
- New route currently returns HTTP 404 on the already-running API because its process has not been restarted. Listener PID 32548 was verified as `python.exe -m atlas.api.app`.
- No process was restarted or terminated. Restart requires explicit authorization.
- No Nobitex private API request was made and no credential values were read.
- No account mutation, order placement, Git commit or push occurred.

## Operational blockers

1. The API process must be restarted in a controlled window to load the new route; then verify protected and unprotected responses.
2. A real Nobitex read-only probe is a separate action and requires explicit approval. It will access private Margin wallet/position endpoints only, not Futures.
3. The adapter returns a non-atomic snapshot with no source timestamp. It cannot certify account equity or Futures liquidation risk.
4. No live trading capability is implemented or authorized. Current system remains research/paper-only.

## Decision

The API contract and automated tests are ready on disk. Runtime activation and private-account probing remain gated; the project is not certified for live trading.


## Runtime activation update

- User explicitly authorized restarting only the verified Atlas API listener PID 32548.
- Guarded `scripts/api-stop.ps1` stopped the verified process; guarded `scripts/api-start.ps1` restarted the service successfully.
- New listener PID: **33936**, bound to **127.0.0.1:8766**.
- Health endpoint: `online`, `dry_run=true`, `live_trading_enabled=false`.
- Safety endpoint: `execution_authorized=false`, `order_routes_available=false`, `wallet_access=false`.
- New Nobitex status endpoint returned HTTP 200 and `CREDENTIALS_MISSING`; no credential values were returned. `private_api_probe=NOT_PERFORMED`, `account_snapshot=NOT_AVAILABLE`, `futures_risk_certified=false`.
- The API is configured in tokenless loopback mode; this route is not exposed beyond localhost. Private-network binding is guarded by token and TLS checks.
- No process other than the previously approved Atlas API listener was restarted.
