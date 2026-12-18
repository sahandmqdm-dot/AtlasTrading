# Upstream Failure Classification and Recovery

## Scope

This runbook covers the read-only Atlas OKX market-data path consumed by APEX. Atlas remains the market-data authority; APEX must not silently replace it with a direct exchange collector.

## Failure classes

| Condition | Atlas HTTP status | Error code | Handling |
|---|---:|---|---|
| Upstream request timeout | 504 | UPSTREAM_TIMEOUT | Retry with bounded exponential backoff; keep the snapshot rejected. |
| Connection refused/reset, DNS resolution, route/network failure, urllib transport error, Windows socket error | 503 | UPSTREAM_UNAVAILABLE | Diagnose the Atlas process network context and provider reachability; do not label as invalid input. |
| Upstream 429/503 | 503 | UPSTREAM_UNAVAILABLE | Respect provider rate limits and retry-after guidance where available. |
| Upstream 5xx other than 503/504 | 502 | UPSTREAM_BAD_GATEWAY | Preserve failure state; retry with bounded backoff. |
| Invalid symbol, timeframe, schema or snapshot input | 422 | SNAPSHOT_REJECTED | Do not retry unchanged input; correct the request or data contract. |

## Safety invariants

- A failed fetch must never produce an accepted snapshot or update the PIT store.
- A failed or stale source must not be replaced silently by Bitget, Gate, or another provider.
- Data-quality gates remain strict; no timeout or coherence threshold is relaxed to improve apparent availability.
- DRY_RUN=true, LIVE_TRADING_ENABLED=false, execution_authorized=false, and order_routes_available=false remain mandatory.
- A healthy HTTP health endpoint proves process liveness only; it does not prove exchange reachability or data freshness.

## Diagnosis sequence

1. Read Atlas and APEX health endpoints separately.
2. Inspect the latest collector status and error record, including consecutive failures and next retry time.
3. Probe the provider from the same host/runtime context as the Atlas service, using a bounded timeout and a public read-only endpoint.
4. Compare that result with a direct provider-adapter probe from the project virtual environment. A mismatch indicates process-environment, proxy, identity, DNS, or startup-context drift; it is not evidence that the provider is universally down.
5. Confirm that the failed request did not create an accepted PIT snapshot or fan-out report.
6. After a code fix, run focused tests and the full Atlas suite before scheduling a controlled service restart. Do not restart a production listener merely to test an unverified patch.

## Current incident note — 2026-12-13

- Direct OKX adapter health and a 30-candle BTCUSDT read succeeded from the Atlas project virtual environment.
- The currently running Atlas API still returned HTTP 422 for a transport failure. This exposed a classification defect: urllib connection errors wrapped in OKXMarketDataError were being treated as invalid snapshot input.
- The source code now maps common transport markers (urlopen error, WinError, connection refusal/reset, DNS and route failures) to HTTP 503 / UPSTREAM_UNAVAILABLE; genuine invalid input remains HTTP 422 / SNAPSHOT_REJECTED.
- Regression tests cover both branches. The full Atlas suite passed after the change.
- The running Atlas listener has not been restarted; therefore this correction is on disk but is not yet active in that process. Runtime activation requires a separately approved, controlled restart.
