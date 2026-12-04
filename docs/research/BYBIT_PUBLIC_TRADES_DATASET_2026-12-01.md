# Bybit public trades archive — 2026-12-01

## Acquisition

- Downloaded directly on Android/Termux from `https://public.bybit.com/trading/` on 2026-12-02.
- Dataset directory: `data/external/bybit/trades/2026-12-01/`.
- Market: Bybit USDT linear public executions.
- Symbols: BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, DOGEUSDT.
- Total compressed bytes: 163,498,096 (~156 MiB).
- Total trade rows (excluding CSV headers): 4,546,963.
- All five gzip archives passed `gzip -t`; all five SHA-256 checks passed.
- `manifest.json` contains exact file sizes, row counts, source columns, first/last rows and hashes; `SHA256SUMS` verifies the raw files.

## Important interpretation

These are raw public trade prints, not OHLCV candles, L2 order-book depth, mark/index-price candles, funding history or liquidation records. They are stored separately and were not inserted into the existing OHLCV database. Build derived bars/flow features in a separate, reproducible transformation step.

## Collection audit at 2026-12-02 15:49 UTC

- AI forecast capture worker started at 2026-12-02 05:32:20 UTC; latest observed cycle at 15:47:53 UTC: 10h 15m 33s elapsed, cycle 42, five symbols captured/deduplicated in the latest cycle, no failures in that cycle. Its interval is 900 seconds.
- Worker config lists Bitget, OKX and Bybit, but the latest cycle used Bitget for all five symbols. Across the AI prediction table there were 7,803 Bitget and 357 Bybit records (8,160 total); Bybit rows were limited to DOGE/ETH/SOL/XRP, with none for BTC in this capture table.
- The 90-day research DB currently has 43,195 candles, 1,350 funding records and 3,617 top-of-book snapshots; every row in these three tables is sourced from Bitget. `order_book_levels` is empty.
- The execution-cost/order-book collector started at 09:58:10 UTC but its state stopped updating at 15:06:54 UTC. It had 10 consecutive failed cycles, 0 successful symbols and 5 failures in its last cycle; its process was absent during the audit. Last recorded order-book rows end at 14:56:10 UTC.
- Bybit REST `api.bybit.com` returned a CloudFront country-block response from this Android connection. The public historical archive host was reachable, so the static trade files could be downloaded even though live REST collection was blocked.

This audit is a point-in-time snapshot; rerun the process/state/database checks before claiming later operational status.
