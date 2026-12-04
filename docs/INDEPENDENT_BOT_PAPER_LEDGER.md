# Independent bot paper ledger


`atlas/trading/bot_ledger.py` is a paper-only SQLite accounting module for multi-bot research. Each bot can independently hold a paper position in a symbol; one bot cannot duplicate its own open symbol, while other bots are isolated by `bot_id`.


## Accounting
- Entry and exit fills apply adverse directional slippage (configured at ledger construction).
- Fees are charged on both entry and exit notional.
- Closed trade `net_pnl` subtracts both fees from gross PnL.
- `summary(bot_id)` reports realized-only trade statistics and equity curve, peak-to-trough absolute drawdown, win rate, expectancy, averages, profit factor, total fees, and open-position count. Omitting bot_id aggregates all ledger records.
- Optional `signal_id` is unique within a bot to prevent repeat entries from the same signal key.


## Guardrails and limitations
- No wallet, exchange account, API key, or live order integration.
- No partial fills, partial closes, funding, liquidation, portfolio mark-to-market, or time-weighted capital return model.
- The equity curve is a cumulative realized-PnL curve starting at zero, not account equity.
- This ledger is not yet connected to the fleet router or dashboard; integration requires explicit adapter work and separate tests.
