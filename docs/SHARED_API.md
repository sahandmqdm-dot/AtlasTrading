# Atlas Shared API and Multi-Client Dashboard

## Current topology

- Streamlit desktop dashboard: `http://127.0.0.1:8501`
- Shared read-only API: `http://127.0.0.1:8766`
- Android Termux dashboard: its own local server on port `8765` (not yet a remote client of the Windows API).

The Streamlit dashboard reads the shared API's safety state, 15-agent roster and paper-bot registry. Its research panels still call the local domain services directly; this is an incremental migration, not yet a claim that every feature is served through the API.

## Read-only API routes

- `GET /api/v1/health` — minimal service health.
- `GET /api/v1/system/safety` — DRY_RUN, execution lock and provider identity.
- `GET /api/v1/account/nobitex/status` — protected configuration/readiness metadata only; never probes the private API or returns credentials/account data.
- `GET /api/v1/agents` — deterministic 15-specialist roster.
- `GET /api/v1/fleet/bots` — persisted paper bot profiles.
- `GET /api/v1/replay/events` — replay event journal and hash-chain verification.

No POST, PUT, DELETE, exchange-order, wallet or credential endpoints are exposed.

## Windows lifecycle

Run from the repository root:

- `scripts\api-start.ps1` — starts or adopts only a verified Atlas API process.
- `scripts\api-stop.ps1` — stops only the PID recorded for the verified API process.
- `scripts\start.ps1` — starts the API first, then Streamlit.
- `scripts\stop.ps1` — stops the API and Streamlit.
- `scripts\status.ps1` — checks Streamlit and API health.

## Remote Android access

The API defaults to `127.0.0.1` and is therefore not reachable from Android or another LAN device. This is intentional. To enable a remote client later, configure all of the following:

1. A specific private IPv4 address in `ATLAS_API_BIND_HOST` (never `0.0.0.0`).
2. A random bearer token of at least 32 characters in `ATLAS_API_TOKEN`.
3. Valid TLS certificate and private key paths in `ATLAS_API_TLS_CERT` and `ATLAS_API_TLS_KEY`.
4. Firewall scope limited to the trusted private network.
5. A mobile client that verifies the certificate and sends the bearer token; never disable TLS verification.

Do not expose port 8766 to the public internet, use router port forwarding, or share API credentials in chat.

## Execution safety

`core/exchange.py` remains hard-locked with `DRY_RUN = True` and `LIVE_TRADING_ENABLED = False`. The API contains no order placement route. Gemini remains advisory-only and separately opt-in.
