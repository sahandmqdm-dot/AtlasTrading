# Atlas Canonical Market Events Read API v1

`GET /api/v1/market-data/events` is a read-only view over Atlas' canonical `market_events` SQLite store. It is not a collector, repair path, PIT certification endpoint, risk approval, or execution interface.

## Authentication

Use a dedicated `ATLAS_READONLY_TOKEN` or `CHARTANALYZER_READONLY_TOKEN` Bearer token with at least 32 characters. The normal Atlas API token is also accepted. Bind the service to loopback or a private network protected by TLS and a strong token.

## Query contract

- `symbol`: one of `BTCUSDT`, `ETHUSDT`, `ZECUSDT`, `SOLUSDT`, `XRPUSDT`, `NEARUSDT`.
- `market_type`: `PERPETUAL` or `MARGIN`.
- `kind`: optional event kind; for Futures ticker consumers use `TICKER`.
- `venue`: optional exact venue filter.
- `limit`: 1–500.
- `available_from`: optional timezone-aware ISO-8601 lower bound.

The approved external Futures confirmation venues are exactly Bitget, Gate, KuCoin, MEXC and OKX. Bybit and Binance are excluded. Provider-native symbols are mapped without rewriting stored event identity: KuCoin BTC uses `XBTUSDTM`; OKX uses `BTC-USDT-SWAP`; Gate/MEXC use `BTC_USDT`.

## Response and safety

The response schema is `atlas.market-events.read.v1`. Each event preserves its event ID, venue, native symbol, market type, kind, timestamps, source, payload, backfill marker and PIT candidate assessment. Reads use SQLite read-only mode; partition archives must be declared read-only and schema-compatible. Missing stores, invalid manifests, missing partitions, conflicting event IDs and malformed payloads fail closed.

The response always declares `risk_authorized=false`, `execution_authorized=false`, and `order_submission_enabled=false`. `pit_candidate=true` is only a local lineage/timestamp screening result; it is not PIT certification.

## Open Interest normalization gate

Consumers must not infer Open Interest units from a venue name or field name. A ticker payload is consumable by ChartAnalyzer only when it explicitly includes `open_interest_unit` (`BASE_ASSET`, `USD_NOTIONAL`, or `CONTRACTS`). `CONTRACTS` additionally requires a verified positive `contract_size_base`. Atlas producers must establish those values from exchange contract metadata; this API deliberately preserves payload provenance and does not invent a multiplier.
