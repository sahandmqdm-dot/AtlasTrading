# Atlas Canonical Futures / Margin Events API

## Purpose

Atlas Windows `runtime/atlas_market_data.sqlite3` remains the canonical, append-only market-event store. This API is a read-only consumer surface for APEX, ChartAnalyzer and research tools; it does not create exchange collectors, write market events, calculate account risk, or submit orders.

## Endpoint

`GET /api/v1/market-data/events`

Supported query parameters:

- `symbol`: one of `BTCUSDT`, `ETHUSDT`, `ZECUSDT`, `SOLUSDT`, `XRPUSDT`, `NEARUSDT` (default `BTCUSDT`). Gate underscore symbols are normalized.
- `market_type`: `PERPETUAL` (default) or `MARGIN`.
- `venue`: optional; Futures accepts `bitget`, `bybit`, `gate`, `kucoin`, `mexc`; Margin accepts only `nobitex`. Binance is deliberately excluded. OKX is not exposed until canonical events are present and audited.
- Canonical symbol mapping is venue-specific: Gate/MEXC use `BASE_USDT`; KuCoin linear USDT contracts use `BASEUSDTM`, with BTC represented as `XBTUSDTM`. Consumers must request the canonical Atlas symbol, not the venue-native symbol.
- `kind`: optional event kind. Futures: `CANDLE`, `TICKER`, `ORDERBOOK`, `TRADE`, `TRADE_AGGREGATE`. Margin: `INSTRUMENT`, `ORDERBOOK`, `TRADE`.
- `limit`: 1-500 (default 100).
- `available_from`: optional timezone-aware ISO-8601 lower bound.

The response preserves `observed_at`, `available_at`, `received_at`, `exchange_ts_ms`, `source`, `snapshot_id`, `is_backfill` and the original JSON payload. It returns `pit_candidate` as a metadata check only and embeds the full Clock Authority ingestion-gate result in `clock_gate`.

## Consumer requirements

A consumer must reject the feed for PIT-sensitive work unless `clock_gate.status == PASS_FOR_LOCAL_TIMESTAMPING`, `timestamp_ingestion_allowed == true`, `journal_integrity == VALID`, `reasons == []`, and the required source/quorum evidence is present. It must separately check freshness, gaps, duplicates, lineage and backfill. `pit_candidate == true` alone is not PIT certification.

`risk_evidence_complete`, `risk_authorized`, `execution_authorized` and `order_submission_enabled` remain false. Public Nobitex margin events are not private account positions, maintenance-margin tiers, liquidation prices or permission to calculate a safe liquidation threshold.

## Access and storage

The API reads the logical Atlas store through SQLite read-only mode. The partition manifest resolves the active F: database and the read-only C: historical archive; both remain separate and are queried as one logical dataset with event-ID deduplication and conflict detection. Missing or inconsistent partitions fail closed. The API does not initialize, merge, or mutate either database. The main API token or dedicated `ATLAS_READONLY_TOKEN` / `CHARTANALYZER_READONLY_TOKEN` can authorize a request. Tokenless mode is only appropriate while the API is bound to loopback; do not expose this endpoint on a private/public interface without authentication and TLS.

## Runtime deployment status

The five-venue mapping is implemented and tested in the current worktree. The live listener on port 8766 has not been restarted: its KuCoin request still returns HTTP 422. The controlled restart script refused to touch 8766 because the health-checked fallback listener on 8767 is not active. Do not assume the five-venue mapping is live until a controlled restart passes health and bearer-auth checks.

## Current data limitations

Canonical event history currently contains Futures events for Bitget, Bybit, Gate, KuCoin and MEXC, plus Nobitex Margin instrument/orderbook/trade events. Coverage is not uniform: the elapsed portion of the planned 168-hour window (about 126.7 hours at the last audit) showed approximately 96.3-96.7% one-minute candle presence on Bitget/Gate, 99.97-99.99% on Bybit, and approximately 54-59% on KuCoin/MEXC because their candle collection began later. Nobitex Margin orderbook minute presence was 100% across that elapsed portion, with a 10-second p95 inter-event gap and a 40-second maximum. The corrected 168-hour window ends at 2026-12-28T16:48:35Z. Trade events are activity-driven and must not be interpreted as fixed-cadence coverage. OKX has not yet been verified as a canonical event source. Historical mark-price candles, funding-rate history, open-interest history, long/short history and exchange risk-tier snapshots are not yet a complete canonical dataset. Consumers must not synthesize those missing histories from the latest ticker.
