# Paper Fleet Coordinator
`atlas/agents/paper_fleet_coordinator.py` coordinates `CentralSignalRouter` with independent `BotLedger` accounts and the multi-bot risk preflight.

## Processing
1. Router filters freshness, risk approval, enabled state, symbol/timeframe/direction, and confidence.
2. Caller-provided paper price, per-bot quantities and risk budgets are validated.
3. Existing open paper positions are combined with all proposed bot allocations for gross, net, per-bot, symbol concentration and stop-risk checks.
4. Any central risk failure blocks the entire proposal batch.
5. On passing, positions are opened independently in BotLedger with signal IDs and paper fees/slippage.

## Limits
- No exchange calls, API keys, wallet access, or real order placement.
- All proposed prices/quantities are caller inputs; production feed integration not included.
- No atomic cross-bot SQLite transaction: if a DB failure occurs during sequential opens, earlier opens may remain. Risk approval is batch preflight, not transactional execution.
- Existing positions' stop-risk is approximated with 1% for preflight because BotLedger currently stores no stop; candidate stop distance is caller-supplied. Treat this as an incomplete risk model and keep paper-only.
- Router dedup memory is process-local. Ledger unique signal IDs add persistent protection after proposals reach the ledger.
