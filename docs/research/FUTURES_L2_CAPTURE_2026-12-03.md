# Futures L2 Capture and Replay Authorization — 2026-12-03

## Scope and safety
- Public, read-only Bitget USDT-perpetual market data only.
- No order endpoints, API keys, live execution, or exchange account access.
- DRY_RUN remains mandatory; this collector cannot place orders.
- ramzinex_spot depth is still spot-shadow-only and is never promoted to Futures evidence.
- Bybit public requests from the Android network have returned HTTP 403; no synthetic Bybit snapshots are generated.

## Bitget Futures L2 collector
scripts/android/collect_bitget_futures_l2.py captures REST full-book snapshots with up to 50 levels per side by default.
- Source is fixed to bitget_linear.
- Exchange timestamp comes from the response ts; local receive and processing timestamps are stored separately.
- Rejects snapshots older than the configured age bound or more than 250 ms in the future.
- The normalized store validates finite positive prices/sizes, duplicate prices, descending bids, ascending asks, and an uncrossed book.
- Snapshot mode is ATOMIC_REST_FULL_SNAPSHOT. Sequence continuity is not applicable to independent full snapshots; this is not a delta-stream sequence guarantee.
- Provenance is stored in futures_l2_snapshot_metadata, with FUTURES_LINEAR_USDT_PERPETUAL scope and explicit execution_authorized.
- Strict replay loads L2 only when a matching metadata row authorizes the exact symbol, exchange timestamp and source.

## Candle capture
scripts/android/collect_bitget_futures_replay_bars.py stores only closed Bitget linear candles (1m, 5m, or 15m). It intentionally excludes the currently forming candle. Historical candles can be backfilled from the exchange, but historical L2 depth cannot be reconstructed from OHLCV.

## First live verification
On 2026-12-03, the first one-shot capture successfully stored 50 bid and 50 ask levels for BTCUSDT, ETHUSDT and SOLUSDT. The next cycle showed exchange-to-receive ages between 0.16 and 0.47 seconds. The collector was then started continuously at a 10-second target interval.

The database initially had 7,476 Ramzinex Spot L2 snapshots and no Futures L2 depth. At the latest checkpoint, Bitget Futures had 214 full-book snapshots (21,400 levels), of which 211 snapshots were authorized and 3 early future-dated snapshots were explicitly revoked. Authorized snapshot ages averaged 0.338 seconds and peaked at 1.237 seconds. Counts are point-in-time and continue to grow while the worker remains active.

## Replay limitation
At the first strict replay attempt, stored 15m candles ended at 2026-12-01 20:00 UTC, while newly captured Futures L2 began on 2026-12-03. No historical L2 was fabricated or time-shifted to force overlap. The replay therefore remains diagnostic / INSUFFICIENT_DATA until candle and L2 timestamps overlap with adequate execution-time coverage.

## Tests
Targeted tests cover fresh/stale/future-dated snapshot rejection, Futures-vs-Spot authorization filtering, closed-candle persistence, Bitget parsing, storage, and replay. No strategy is promoted by this data-collection change.

## First strict overlap replay
A short 1m diagnostic replay subsequently achieved complete quote coverage for its five execution events:
- Top-of-book status: OBSERVED_TOP_OF_BOOK; 5 observed; 0 missing.
- L2 status: OBSERVED_L2_VWAP; 5 observed; 0 missing.
- L2 estimated impact: 0.0 bps for this tiny sample (fills stayed at best available levels).
- 3 simulated trades; net PnL +0.4811 quote units; fees 0.2996 quote units; profit factor 5.8020.
- The sample is far too small to infer strategy edge; account drawdown remains invalid under the fixed-notional replay basis. The report now explicitly sets strategy_promotion_eligible=false. The separate execution-cost coverage flag only indicates complete observed quote coverage for this run.
- A previous run correctly failed closed on a 17:41:00 missing L2 timestamp. That startup gap was not papered over; as the rolling evaluation window advanced, all five execution events became covered.
- Three early snapshots with exchange timestamps ahead of local receive time were revoked (execution_authorized=0). The collector was tightened to reject any future-dated exchange snapshot, including sub-second clock anomalies.

## Current worker topology
- Bitget Futures L2: 10-second target interval, 50 levels/side, BTC/ETH/SOL.
- Bitget closed 1m bars: 15-second polling, five symbols.
- Bitget closed 15m bars: 60-second polling, five symbols.
- Existing market-data, funding, forecast and Ramzinex Spot shadow workers were left running.
