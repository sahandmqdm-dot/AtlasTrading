# Multi-venue forecast capture and Ramzinex L2 persistence — 2026-12-03

## Scope and safety

This change is research-only. All exchange adapters use public market-data endpoints. No API credentials, private endpoints, order placement, or execution authorization are used. The existing paper-only and Kill Switch boundaries are unchanged.

## Forecast source isolation

The capture worker now attempts Bitget, OKX, and Bybit independently for every configured USDT perpetual symbol. It instantiates a one-provider OHLCV router per attempt; a failure at one venue does not silently substitute another venue's candles.

The prediction journal already stores the source provider in each observation and has a provider-aware source-candle uniqueness key. The outcome service now resolves venue-origin observations only with candles from the same venue. Legacy model-origin records (for example provider=gemini) retain the prior public-provider fallback behavior. If the matching venue is unavailable, the forecast remains pending rather than being resolved from another exchange.

This separation prevents cross-venue candles from being mislabeled as same-source outcomes. It does not make the venues statistically independent: shared market moves and correlated liquidity remain, and evaluation must cluster observations by time block and market before any strategy promotion.

## Ramzinex L2 archival

scripts/android/ramzinex_l2_persist_worker.py reads the existing Ramzinex shadow JSONL archive and writes normalized levels into order_book_levels plus the top-of-book projection into order_book_snapshots. Its metadata table records receive time, processing time, per-level timestamp coverage, and explicit source limitations.

Important limitation: the current Ramzinex REST response exposes timestamps attached to individual order levels, not a verified timestamp for the complete order-book snapshot. The worker therefore records SNAPSHOT_TIMESTAMP_UNAVAILABLE; it does not infer snapshot freshness from the newest order timestamp. The REST response also does not provide a sequence identifier, so sequence-gap detection is explicitly marked unavailable.

Legacy levels are sorted by price before persistence (bids descending, asks ascending). No levels are discarded by sorting. The data source is tagged ramzinex_spot and SPOT_SHADOW_ONLY_NOT_FUTURES_EXECUTION_EVIDENCE; it must not be used as if it were Ramzinex futures depth or as execution-authorizing evidence.

## Commands

One-time import:

    python scripts/android/ramzinex_l2_persist_worker.py --once

Continuous import:

    python scripts/android/ramzinex_l2_persist_worker.py --interval-seconds 10

The worker has a single-instance lock and a byte-offset cursor. Existing collector JSONL files remain the source archive; the SQLite writes are idempotent.

## Verified checkpoint

- Full repository test suite: 1,193 passed in 84.67s.
- Targeted outcome-service, scheduler, market-quality, L2 worker, and OHLCV-store suite: 44 passed.
- Final L2 worker regression suite: 5 passed.
- Compileall and git diff --check completed with exit code 0.
- Forecast capture cycle: 5/5 Bitget symbol captures succeeded; 5/5 OKX and 5/5 Bybit attempts returned HTTP 403 in the current Android network. The research-only quality profile uses min_score=75 with a hard stale cutoff of 1.5 timeframe intervals; this does not relax execution/risk gates.
- Outcome worker cycle: 69 forecasts resolved, 363 remain pending for their required future horizon; 2 provider fetch errors were recorded for Bybit-origin observations. No cross-venue fallback was used for those observations.
- Ramzinex L2 database audit at checkpoint: 7,031 snapshots and 140,590 normalized levels. 7,028 snapshots contained 10 bid + 10 ask levels; 3 contained 5 + 5. Zero missing sides and zero crossed books were found. The continuously running writer subsequently advanced the archive to 7,041 snapshots and 140,790 levels.
- All 7,031 Ramzinex metadata rows explicitly state SNAPSHOT_TIMESTAMP_UNAVAILABLE and NOT_PROVIDED_BY_REST_ENDPOINT for sequence data. These are spot-shadow snapshots, not futures execution evidence.
- The L2 persistence worker is running continuously and is now idempotent/forward-following; non-OK collector records are skipped separately from malformed-record errors.

## Remaining work

1. Continue monitoring the live L2 stream and retain the raw JSONL archive for any later high-throughput backfill.
2. Restore OKX/Bybit public market-data reachability before claiming multi-venue capture; the current 403 responses mean only Bitget is contributing forecasts on this connection.
3. Add source timestamp / sequence support only if the venue endpoint provides a real snapshot timestamp or sequence value. Until then, keep those quality dimensions unavailable rather than fabricating a PASS.
4. Evaluate forecasts and strategy candidates using costed, out-of-sample trade outcomes; directional candle forecasts alone are not profitability evidence.
