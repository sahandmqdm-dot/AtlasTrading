# Source-Separated Futures Funding Capture — 2026-12-03

## Engineering change

- Added `funding_settlements` with composite primary key `(symbol, timestamp, source)`.
- Preserved the legacy `funding_rates` table and migrated its existing rows with `INSERT OR IGNORE`; no historical row was deleted.
- Added optional `receive_ts` to distinguish exchange settlement time from local observation time.
- Re-observing the same venue/symbol/settlement/rate is idempotent and refreshes the receive heartbeat. A changed rate at the same source timestamp remains a hard data conflict.
- `get_funding_rates(..., source=...)` isolates venues. If multiple venues exist and no source is supplied, the store refuses to merge them silently.
- Agent replay accepts `--funding-source` so funding costs are not cross-venue blended.
- Added `scripts/android/collect_funding_history.py`: independent Bitget/Bybit collection, one provider failure does not suppress the other, default one-hour interval, read-only public endpoints only.

## Android live checkpoint

- Database: `runtime/state/research_90d_clean.sqlite3`.
- Legacy rows migrated: 1,350 (270 per each of BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, DOGEUSDT).
- One-shot collection on 2026-12-03: Bitget fetched 100 rows per symbol, added 5 newer settlements per symbol, and recognized 95 overlaps per symbol.
- Bybit public funding-history requests returned HTTP 403 for all five symbols. No Bybit rows were fabricated or inserted.
- The hourly collector is running as PID 25826; its first cycle successfully re-observed all 100 Bitget rows per symbol with zero duplicate inserts and independently logged Bybit 403 failures.
- Replay smoke test with explicit `--funding-source bitget` completed for 120 BTCUSDT candles: 8 simulated trades, net PnL -3.2395 quote units, fees 0.7996, four funding events in the candle range (one during the evaluation segment), and zero funding charged because the simulated positions did not incur a settlement while open. This is a wiring smoke test, not a strategy validation result.
- The smoke report explicitly retains `dry_run=true`, `live_trading_enabled=false`, and marks account drawdown as invalid for its fixed-notional basis.
- The Bitget settlement series currently spans 2026-09-03 through 2026-12-03 for these five symbols. This is settlement-history availability, not a strategy-performance validation result.

## Safety and evidence policy

- Public market-data collection only; no order endpoint or live execution path is involved.
- Paper-only mode and Kill Switch remain unchanged.
- Venue histories must be analyzed independently. Do not mix funding settlements across venues or infer missing events.
- Keep the 168-hour forward execution-cost coverage gate, freshness checks, gap checks, and cost-aware OOS promotion requirements intact.
