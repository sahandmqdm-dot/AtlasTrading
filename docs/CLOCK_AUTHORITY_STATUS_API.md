# Atlas Clock Authority Status API

The canonical status API already lives in `atlas.api.app`. It projects the verified append-only journal and does not run network probes, adjust Windows time, certify PIT, or authorize execution.

## Start

Run the collector in one PowerShell session:

```powershell
Set-Location F:\TradingProjects\Atlas-Ecosystem\modules\AtlasTrading
.\scripts\start_clock_authority.ps1
```

The launcher prefers the project virtual environment and falls back to the PATH Python only after verifying that it can import Atlas Clock Authority. It enforces a single runner and samples every 60 seconds. Stop it with `.\scripts\stop_clock_authority.ps1`.

Run the existing Atlas API in a second session:

```powershell
Set-Location F:\TradingProjects\Atlas-Ecosystem\modules\AtlasTrading
$env:ATLAS_API_BIND_HOST = "127.0.0.1"
$env:ATLAS_API_PORT = "8766"
python -m atlas.api.app
```

## Consumer contract

- GET `http://127.0.0.1:8766/api/v1/market-data/clock-authority`
- When API authentication is configured, the existing Atlas API accepts its normal API token or the dedicated `ATLAS_CLOCK_AUTHORITY_TOKEN` / `CHARTANALYZER_READONLY_TOKEN`.
- Tokenless mode is permitted only with the default loopback bind. Do not bind this API to a LAN address without TLS and a strong token.
- The documented direct invocation is for local same-machine consumers. The hardened `api-start.ps1` launcher requires a provisioned virtual environment and bearer-token file; neither was present during this verification.
- The endpoint reads and verifies the journal; it never creates or mutates journal state.
- HTTP `AVAILABLE` means the journal projection is readable. Consumers must separately require `authority_policy_status=PASS_FOR_LOCAL_TIMESTAMPING`.
- The status response includes the nested `ingestion_gate` result. The separate `/api/v1/market-data/clock-authority/ingestion-gate` endpoint exposes the same stricter decision independently.
- The ingestion gate requires three consecutive stable quorum cycles; one successful probe cycle cannot open it.
- PIT certification, PIT gate passage, execution authorization and live trading are always false in this contract.

A stale, missing, or blocked cycle remains unavailable for analysis. Do not interpret a healthy host clock alone as exchange event-time certification.

Last local verification on 2026-12-19: journal `VALID`, authority policy `PASS_FOR_LOCAL_TIMESTAMPING`, three-cycle ingestion gate `PASS_FOR_LOCAL_TIMESTAMPING`, consensus offset approximately `-13.179 ms`, uncertainty approximately `81.821 ms`. The collector remained active at 60-second intervals during verification.
