# Multi-Asset Futures Market Data Capture — 2026-12-03

## Scope

Upgraded the Android/Termux read-only collector at
`scripts/android/futures_quality_collector.py`.

The default research watchlist now includes BTC, ETH, LINK, HYPE, ZEC, NEAR,
ENA, SUI, ARB, INJ and PEPE. A symbol is a collection candidate, not a trade
recommendation or an assertion that every venue lists the contract.

## Changes

- Collects mark price, derivatives metrics (funding/open interest/turnover when
  supplied by the venue), completed 5m OHLCV and timestamped order-book snapshots
  as independent endpoint families.
- Persists completed OHLCV through the existing idempotent OHLCV store.
- Adds `futures_market_observations` to the research SQLite database. Each raw
  observation carries provider, symbol, market type, event family, exchange
  timestamp, receive timestamp, processing timestamp, quality state and JSON
  payload.
- Uses a deterministic SHA-256 event key. Re-observing an identical exchange
  event does not create duplicate rows; observations from different venues remain
  separate.
- Records stale/future observations as diagnostics rather than silently
  discarding their provenance. A missing endpoint family does not suppress
  successful sibling families.
- Compares marks only when both venues report fresh observations. Cross-venue
  comparison remains diagnostic and does not authorize arbitrage or execution.
- Writes cycle JSONL with flush + fsync and applies bounded retention to the
  raw-observation table and daily JSONL files.

## Runtime

Collector command:
```bash
python scripts/android/futures_quality_collector.py --interval-seconds 120 \
  --database runtime/state/research_90d_clean.sqlite3
```

The collector is running under Termux as a background process (PID 24580) with
logs at `runtime/logs/futures_quality_collector.log`.

A one-symbol BTC smoke capture completed. It wrote seven independent observations
to SQLite: both venues supplied mark, metrics and book observations; Bybit
supplied a completed 5m OHLCV observation. The Bitget OHLCV family did not
produce a persisted event in that smoke cycle and must be treated as missing,
not inferred from Bybit.

## Verification

- Python compile check passed.
- Focused market-data, OHLCV-store and cross-venue tests: 42 passed.
- `git diff --check` passed.
- New collector-specific tests cover event idempotency, provenance and stale /
  future timestamp classification.

## Important limits

- The full 11-symbol collector cycle is asynchronous; do not assume all symbols
  have already been populated until the log and SQLite manifests confirm it.
- Bybit and Bitget availability is symbol- and network-dependent. Errors are
  retained per provider/family; no synthetic fallback is used.
- This collector is forward capture. Historical OHLCV backfill remains a
  separate ingestion job and must be verified per symbol/timeframe.
- Ramzinex data remains a separate spot/shadow dataset unless a documented,
  verified Futures contract endpoint is available. Spot L2 must never be
  relabeled as Futures evidence.
- This collector is read-only. It has no order-placement path and does not
  change DRY_RUN, LIVE_TRADING_ENABLED, wallet permissions or Kill Switch.
