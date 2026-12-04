# Paper Engine v2 (simulation only)

`BotLedger` now persists stop-loss, take-profit, mark price, and cumulative funding alongside paper positions. It still has no exchange execution path.

## Position lifecycle
- `open_position` and `open_positions_batch` initialize paper marks at the simulated entry fill.
- Batch opening runs in a single SQLite `BEGIN IMMEDIATE` transaction; a failure rolls back the complete batch.
- `update_mark(symbol, mark_price)` updates open positions and closes positions on stop/TP. When both levels would be crossed by a supplied mark, stop-loss is prioritized conservatively.
- Stop and TP levels are validated relative to entry and direction.
- `apply_funding(symbol, funding_rate)` uses a simplified convention: positive funding rate means LONG pays and SHORT receives. `funding_paid` stores signed payments (positive paid, negative received), and net PnL subtracts that value.
- `mark_to_market(bot_id)` provides realized PnL, open unrealized PnL estimate, gross notional, net directional notional, and open count from stored marks.

## Limits / cautions
- Mark prices are caller-supplied. No stale-mark age guard exists in the ledger yet; callers must enforce data freshness.
- This funding convention is a generic model, not verified against any specific exchange contract.
- Mark-to-market unrealized PnL currently does not apply estimated exit fees/slippage; realized closes do apply both.
- Stop/TP evaluation uses a discrete mark. It cannot reproduce candle-path behavior, gaps, queue position, or exchange liquidation.
- Funding cadence, contract multiplier, risk tiers, liquidation maintenance margin, and exchange-specific settlement are not modeled.
- The coordinator's paper batch open is now transactional at ledger level; router dedup remains process-local and can consume a signal even when a subsequent risk/opening fails.
- This is simulation-only. No live order routes, exchange credentials, or wallet actions are used.

## Net funding accounting fix
Normal `close_position` now includes cumulative signed funding in realized net PnL as well as mark-triggered exits. `summary()` exposes `funding_paid_net` across positions (positive means paid, negative received). Regression test covers a long paying positive-rate funding at flat price.
