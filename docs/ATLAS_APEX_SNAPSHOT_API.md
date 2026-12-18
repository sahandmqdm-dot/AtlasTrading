# Atlas APEX Snapshot Analysis API

## Endpoint

POST /api/v1/research/apex-snapshot/analyze

The route accepts the serialized APEX InputSnapshot envelope and invokes
atlas.integrations.apex_snapshot.analyze_apex_snapshot. It does not instantiate
a market-data provider or fetch replacement candles. The same snapshot_id and
payload_json sent by APEX are verified before the 15-specialist pipeline runs.

## Security and execution boundary

- The API remains loopback-bound by default (127.0.0.1:8766).
- Private-network binding requires the existing 32+ character bearer token and
  TLS certificate/key checks in resolve_server_config.
- APEX fan-out uses ATLAS_API_TOKEN from the process environment.
- The route exposes no order, wallet, exchange account or live-execution API.
- The response explicitly reports execution_authorized=false and
  order_routes_available=false.
- Analysis can append local research decision-history and audit records. It
  does not submit orders or alter exchange state.
- Payloads larger than 12 MB are rejected.

## Analysis behavior

Atlas requires at least 30 candles in the supplied snapshot. It uses snapshot
as_of as the analysis clock and runs the existing fixed 15-specialist roster,
consensus and deterministic final adjudicator. Funding rate and current open
interest are passed as snapshot metrics. Historical open-interest change is
not inferred from one observation. Provider support is currently restricted
to Bybit linear contracts in this shared-snapshot entrypoint.

The route returns the exact snapshot_id and SHA-256 payload hash alongside
specialist results, data-quality state, consensus, final adjudication, audit
identifiers and an APEX EngineSubmission v1 envelope. The submission binds the
aggregate final adjudication to the source candle rows and funding-rate row
actually passed into the current specialist pipeline. It does not yet provide
per-specialist evidence attribution. A data-quality veto remains a veto; the
API does not relax it.

## Current status

The endpoint has been exercised through an in-process ASGI integration smoke
test using a deterministic synthetic 30-candle fixture. It is not yet a
production TCP/service deployment test. Cross-engine voting remains disabled.
