# Atlas OHLCV Contract v1

## Purpose and authority

`atlas.ohlcv.read.v1` is the canonical, read-only OHLCV delivery contract for Atlas consumers such as APEX-Quant and ChartAnalyzer. Atlas remains the single source of market data. Consumers must use this contract/adapter and must not create parallel exchange collectors.

The endpoint is `GET /api/v1/market-data/ohlcv`. It is a research/data interface only: it cannot authorize risk, submit orders, or enable live trading.

## Authentication and transport

- Every request requires `Authorization: Bearer <token>`.
- Accepted secrets are `ATLAS_OHLCV_READ_TOKEN`, `ATLAS_READONLY_TOKEN`, and `CHARTANALYZER_READONLY_TOKEN` (minimum 32 characters). The general `ATLAS_API_TOKEN` is deliberately not accepted by this read-only endpoint; use a least-privilege read token.
- Tokens must contain at least 32 characters. If no sufficiently strong token is configured, the endpoint fails closed with `503 OHLCV_AUTH_NOT_CONFIGURED`; it never inherits the API's tokenless loopback exception.
- Invalid or missing credentials return `401`, `WWW-Authenticate: Bearer`, and `Cache-Control: no-store`; an unconfigured auth store returns `503` with `Cache-Control: no-store`.
- Never place credentials in URLs, query strings, source code, logs, or reports. Store secrets in the host's protected environment/secret store and rotate them if exposed.
- Remote/private-network API binding must use TLS. Keep the service on loopback or a specifically allowed private interface; do not expose it publicly. Tailscale/private routing is preferred for remote consumers.

## Request

Required query parameters:

- `symbol`: exact provider symbol, uppercase (examples: `BTCUSDT`, `BTC_USDT`, `XBTUSDTM`). Symbols are not silently rewritten across exchanges.
- `timeframe`: one of `1m`, `3m`, `5m`, `15m`, `30m`, `1h`, `2h`, `4h`, `6h`, `12h`, `1d`, `1w`.

Optional parameters:

- `venue`: exact venue identifier.
- `market_type`: exact market type such as `PERPETUAL` or `MARGIN`.
- `from`, `to`: timezone-aware ISO-8601 bounds applied to candle open time; `from < to`.
- `limit`: integer from 1 through 1000; default 500. The response is ordered by open time ascending.

## Response

Top-level fields include `schema`, `status` (`OK`, `DEGRADED`, `NO_DATA`, `UNAVAILABLE`, or `INVALID_REQUEST`), `query`, `count`, `candles`, `has_more`, `invalid_rows_skipped`, `lineage_ineligible_rows`, `legacy_pit_ineligible_rows`, `unknown_volume_unit_rows`, `conflicting_identity_groups`, `read_only`, `pit_status`, `pit_certified`, `risk_authorized`, and `execution_authorized`. Missing raw-payload evidence or unknown volume units make the response `DEGRADED`; consumers must not treat a degraded response as certified input.

Each candle includes:

- identity: `venue`, `market_type`, exact `symbol`, `timeframe`, `open_time`, `close_time`, `source`, `record_id`;
- values: `open`, `high`, `low`, `close`, `volume` as decimal strings (never binary floats), `volume_unit` (`BASE_ASSET`, `CONTRACTS`, or `UNKNOWN`), plus optional `quote_turnover`;
- provenance: `source_event_id`, `source_event_id_kind` (`ATLAS_EVENT_ID` for Atlas-generated event identities), `source_endpoint`, `observed_at`, `available_at`, `received_at`, `timestamp_precision`, `source_timestamp_kind`, `raw_payload_hash`, `normalized_payload_hash`, `payload_hash_kind`, and `evidence_status`;
- state flags: `is_closed` is tri-state (`true`, `false`, or `null` when the source does not establish closure); `data_origin` identifies the event or legacy store; `duplicate_count` and `identity_conflict` expose repeated/conflicting canonical identities.
- eligibility flags: `pit_eligible` is false unless a separate Atlas certification process explicitly marks the record certified. `risk_authorized` and `execution_authorized` are always false.

The canonical series identity is `(venue, market_type, symbol, timeframe, open_time, source)`. Never merge bars from different venues or market types into one OHLCV series without an explicit aggregation policy.

## Data and lineage rules

1. Candle `open_time` is the source candle's open timestamp. It is not `observed_at`, `available_at`, or `received_at`.
2. Chronology must satisfy `observed_at <= available_at <= received_at` when all three are present. Missing values remain null; Atlas must not synthesize them from candle time.
3. Decimal values are serialized as strings. Prices must be finite and positive; volume must be finite and non-negative; `high >= max(open, close, low)` and `low <= min(open, close, high)`. Contract counts remain `CONTRACTS`; Atlas must not convert them to base-asset volume without a verified instrument contract multiplier.
4. Conflicting bars with the same canonical identity are rejected or surfaced as a conflict. They are never silently overwritten.
5. Legacy rows without source identity, raw-payload hash, and complete chronology remain `INELIGIBLE` and `pit_eligible=false`. An Atlas-computed `normalized_payload_hash` protects the stored canonical JSON but is not a provider raw-payload hash and cannot replace it. Historical backfill does not retroactively create PIT evidence.
6. Provider CANDLE events remain in the append-only `market_events` source of truth. The legacy OHLCV dataset is a compatibility/history surface; it must not be used to overwrite canonical event records.
7. Consumers must reject `UNAVAILABLE`, `DEGRADED`, malformed, stale, or unauthenticated responses and must not infer missing bars.

## Current data-quality gate (2026-12-28)

The latest partition-aware audit is `reports/market-data/OHLCV_PARTITION_CONTINUITY_AUDIT_20261228T030317Z.md`. It found 288,291 CANDLE events across the two active partitions, all missing provider `raw_payload_hash`; the raw-payload archive contains no retained rows. Consequently the live read endpoint correctly reports `DEGRADED` and `pit_certified=false`. This is not repairable by hashing the normalized JSON: historical provider evidence must remain `INELIGIBLE` until genuine source payload evidence is collected.

## Error semantics

- `401`: missing/invalid bearer credential.
- `422`: invalid symbol, timeframe, range, or limit.
- `503`: auth is not configured, the primary store is missing, or the partition manifest/partition schema is invalid or unavailable.

## Versioning and safety

Breaking field or identity changes require a new contract version. `v1` is read-only and `PAPER_ONLY`; no endpoint in this contract can create or modify trading orders. A valid API response is not PIT certification or trading permission.