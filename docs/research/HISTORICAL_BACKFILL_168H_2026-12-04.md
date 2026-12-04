# Historical Futures Candle Backfill — 168 Hours

## Why this change

The continuous replay-bar collector only requests the latest 200 candles per symbol on each cycle. It is a forward collector, not a seven-day historical backfill. This left the inspected 1m replay archive at roughly 500 rows per symbol even though the desired research window was 168 hours.

## Implementation

Added `scripts/android/backfill_bitget_futures_history.py`.

- Uses the public Bitget USDT-Futures historical-candles endpoint through the existing read-only market-data adapter.
- Requests pages of at most 200 rows and walks backward using the oldest exchange candle timestamp as the next `endTime` cursor.
- Requires strict backward cursor progress; a repeated/non-progressing page fails instead of looping or fabricating coverage.
- Persisting only closed candles, with a three-second close grace, inside the requested UTC window.
- Uses the existing source-separated `OHLCVDatasetStore`; existing records are idempotent and conflicting records fail under the store contract.
- Emits per-symbol/timeframe page count, unique closed bars, inserted bars, coverage percentage, gap count, oldest/newest timestamps and stop reason.
- Checks storage capacity before writes and uses a process lock to prevent overlapping backfill runs.
- Supports 1m, 5m and 15m candles; defaults to 168 hours and the five core replay symbols.
- Explicitly reports `execution_authorized=false`; it cannot register bots, dispatch paper orders or call a live order API.

## Run on Android / Termux

Start with the five core symbols and 1m + 15m history:

```bash
cd ~/AtlasTradingAI
python scripts/android/backfill_bitget_futures_history.py \
  --symbols BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT \
  --timeframes 1m,15m --hours 168 \
  --database runtime/state/research_90d_clean.sqlite3
```

A complete 168-hour interval nominally contains 10,080 one-minute bars or 672 fifteen-minute bars per symbol. Actual coverage must be measured from the returned report; API retention, listing history, source outages and gaps can reduce it.

## Important limits

- This backfill is for trade-price OHLCV only. It does not reconstruct historical L2 order-book depth, trades, liquidation tape, Mark Price, Index Price or OI.
- Funding settlement history is collected by its separate source-aware worker and must not be inferred from candle data.
- The Bitget endpoint documents a maximum of 200 historical candles per page and a maximum 90-day query range. The implementation uses a 100 ms inter-page pause, below the documented 20 requests/second rate ceiling.
- Do not use this cross-venue dataset as a substitute for Ramzinex execution evidence. Historical candles are source-labelled Bitget Futures observations.
- A successful backfill is data availability, not evidence of strategy edge or profitability. The costed OOS gate remains independently enforced.

## Validation

Automated tests cover backward pagination, closed-candle filtering, UTC window filtering, cursor non-progress rejection and max-page reporting. No exchange order, account mutation, commit or push is part of this operation.

## Current operational state at implementation

The Android dashboard health probe reported online at `192.168.1.103:8765`, with `dry_run=true`, `live_trading_enabled=false`, `order_execution_routes=false`, and read-only/paper mode. Existing local changes were preserved.


## Live 168h backfill result — 2026-12-04 09:02 UTC

The Android run completed successfully for all five symbols on 1m Bitget USDT-Futures candles. Each symbol used 51 pages and returned 10,079 closed bars against 10,080 expected (99.99% nominal coverage); the one-bar edge difference is the deliberate three-second close grace. Internal missing-interval count was zero for all five symbols. Inserted rows were BTC 8,967; ETH 8,966; SOL 8,965; XRP 8,965; DOGE 8,966. Stop reason was WINDOW_COMPLETE for every symbol. These are OHLCV history results only; they do not fill L2/Mark/Index/OI/liquidation history or certify strategy profitability.


## Final dashboard coverage checkpoint — 2026-12-04

The read-only dashboard status endpoint and the local report builder both returned 10/10 COMPLETE and 10/10 FRESH records (five symbols × 1m/15m), with zero missing internal intervals. Current closed-bar counts were 10,079/10,080 for BTC, ETH, SOL and DOGE 1m; XRP 10,078/10,080; and 671/672 for each symbol at 15m. The sub-100% edge is expected from candle closure grace and the moving time window. This status is a historical OHLCV quality result only; it does not change Futures L2, Mark, Funding, risk or execution gates.


## Post-backfill candle revision audit and quarantine — 2026-12-04 09:14 UTC

A live XRPUSDT 1m collector conflict exposed a real exchange-history revision at 2026-12-04T09:00:00Z: the earlier stored OHLCV differed from the current Bitget candles endpoint. A same-time comparison of the current and historical endpoints later showed agreement, but the original stored row was not overwritten. The discrepancy was recorded in the new `candle_conflicts` audit table and that timestamp is excluded from research reads, manifests, signal-history evaluation, cost-evidence manifests and costed replay inputs.

Added `OHLCVDatasetStore.add_candles_resilient`: it bisects conflicting batches, quarantines only the conflicting timestamp, and continues persisting valid later bars. Previously quarantined timestamps are skipped without repeated alerts. The 1m collector was restarted on the new code; the first cycle quarantined the XRP revision and inserted 10 later bars; the next cycle had zero new conflicts and zero errors. It now applies a 120-second finalization grace before persisting replay candles. Historical backfill also uses a 120-second grace for future runs.

The 168h archive audit is now correctly **9/10 COMPLETE, 1/10 PARTIAL, 10/10 FRESH**, with one quarantined XRPUSDT 1m timestamp and one corresponding internal gap. OHLCV coverage remains 99.95% for XRP 1m; the rest of the 9 reports remain complete. This is more truthful than claiming 10/10 complete. The original conflicting candle remains preserved in the raw table and its old/new payloads are durably audited; it is not used in research or replay.

Dashboard now displays quarantined conflict counts. Mobile server restarted successfully as PID 5680 at 192.168.1.103:8765; DRY_RUN remains true, live trading false, order routes false. Full suite and final post-quarantine tests are being rerun; do not claim final count until they complete.
