# Replay execution-cost integration — 2026-12-03

## Change

`run_agent_replay` can now consume source-filtered top-of-book snapshots from the research SQLite store. For every simulated entry/exit it selects the latest snapshot at or before the execution timestamp (as-of join), never a future quote, and rejects quotes older than the configured maximum age (default 60 seconds). LONG entries buy the ask and exits sell the bid; SHORT entries sell the bid and exits buy the ask. A fill is accepted only when the corresponding top-level quantity covers the simulated quantity. This naturally includes the observed spread in trade PnL.

CLI options:

- `--execution-source bitget_linear` selects one exact venue/source.
- `--require-observed-execution-costs` makes the run fail closed for promotion: any missing/stale as-of quote or inadequate top-level size produces `INSUFFICIENT_DATA` and `execution_cost_promotion_eligible=false`.

For diagnostic continuity, missing quotes still use the configured slippage fallback; the report records missing timestamps and must not be interpreted as cost-complete. The current model does not reconstruct historical quotes, interpolate, or estimate deeper-book market impact. It only uses top-of-book and enforces the top-level size cap. Fee rate is still a configured assumption (`fee_model_status=CONFIGURED_RATE_ASSUMPTION`), not a verified venue/tier fee schedule. Funding is applied only at exact settlement timestamps; event presence alone is not proof of complete funding coverage.

## Verification

- `python -m py_compile scripts/android/run_agent_replay.py atlas/backtesting/agent_replay.py`
- `git diff --check`
- `python -m pytest -q tests/test_agent_replay.py` — 9 passed, including stale/future quote rejection and as-of matching.
- Actual SQLite smoke replay: BTCUSDT, 120 candles, 15m, funding source `bitget`, execution source `bitget_linear`, strict observed-cost mode.

Smoke result: 8 simulated trades; gross PnL -0.916774 quote units; configured fees 0.800357; funding -0.004400; net diagnostic PnL -1.712731. It correctly returned `INSUFFICIENT_DATA`, with 0 observed eligible as-of execution quotes and 13 missing quote timestamps. The persisted forward order-book collector has not captured historical quotes for the replay window. This result is not a strategy-performance claim and is not promotion-eligible.

## Safety

Research/paper replay only. `dry_run=true`; `live_trading_enabled=false`; no live order route was added. Existing uncommitted changes were preserved; no commit or push was made.


## Full-depth L2 execution model (same-day extension)

The replay CLI now also loads source-filtered `order_book_levels` and accepts `--require-l2-execution-costs`. The execution model performs a side-aware depth sweep: buys consume asks from best to worst; sells consume bids from best to worst. It computes the fill VWAP and reports average modeled depth impact in bps relative to the best level. It rejects crossed books, duplicate prices, invalid level ordering, non-positive values, stale snapshots, future snapshots, and insufficient cumulative depth. Top-of-book and L2 must have the same exact source. The strict L2 gate requires observed L2 fills and complete L2 coverage; missing L2 is `INSUFFICIENT_L2_DATA` and makes the replay ineligible for promotion.

### Current database reality

At the final inspection checkpoint, the Android SQLite database contains 13,060 top-of-book rows (423 `bitget_linear`, 251 `bybit_linear`) and 148,590 L2 levels. All 148,590 L2 levels and their 7,431 provenance metadata records are exclusively `ramzinex_spot` for BTC/ETH/SOL/XRP/DOGE. They are explicitly tagged `SPOT_SHADOW_ONLY_NOT_FUTURES_EXECUTION_EVIDENCE`, with exchange snapshot timestamp unavailable and REST sequence unavailable. Futures top-of-book rows exist for `bitget_linear` and `bybit_linear`, but there are no corresponding Futures L2 levels. The replay therefore does not and must not use Ramzinex Spot L2 as Futures depth evidence.

### Strict L2 smoke result

Command: `python scripts/android/run_agent_replay.py --symbols BTCUSDT --limit 120 --start-index 50 --funding-source bitget --execution-source bitget_linear --require-observed-execution-costs --require-l2-execution-costs --output runtime/reports/agent_replay_l2_execution_gate_smoke.json`

Result: 8 simulated trades; `execution_cost_status=INSUFFICIENT_DATA`; 0 eligible observed top-of-book quotes; 13 missing quote timestamps; `l2_execution_cost_status=INSUFFICIENT_L2_DATA`; 0 observed L2 fills; 13 missing L2 timestamps; no impact estimate; `execution_cost_promotion_eligible=false`. Diagnostic net PnL remains -1.712731 quote units with configured fee assumption 0.0005 and funding -0.004400; it is not cost-complete performance evidence. Safety flags remain `dry_run=true`, `live_trading_enabled=false`.

Verification after L2 integration: `python -m pytest -q tests/test_agent_replay.py tests/test_ohlcv_store.py tests/test_execution_data_quality.py` — 35 passed; compile checks and `git diff --check` passed. No worker was restarted; no existing local work was discarded; no commit/push was made.
