# Decision Journal & Dashboard Audit — 2026-12-03

## Dashboard runtime
- Android dashboard is running on the verified private Wi-Fi address `192.168.1.103:8765` with Basic Auth.
- `/api/journal-overview`, `/api/ai-agent-scorecard`, and `/api/bot-fleet` returned HTTP 200 after the fixes.
- The journal overview had returned HTTP 503 because SQLite rows were tuples while the quality assessor expected mappings. The connection now uses `sqlite3.Row`.

## Decision archive integrity and quality
- The append-only hash chain verified: 4,422 records, `valid=true`.
- Data quality remains `SUSPECT`: 3,628 extra records occur across 55 repeated `(symbol, timeframe, provider, candle timestamp)` keys; the largest repeated key represents 34.33% of the archive.
- A dominant repeated group is `BTC-USDT-SWAP / 15m` at the candle timestamp `2026-01-01T19:45:00Z`, repeatedly recorded over multiple days. This is archive duplication, not independent evidence.
- Existing history was not deleted or rewritten because the journal is append-only and hash chained.
- `save_snapshot` now performs provider-aware candle idempotency: repeated analysis for the same market candle and provider returns the original record ID; another provider remains a separate observation. A non-unique lookup index supports the guard.
- The quality assessor now measures duplicate concentration by market, timeframe, provider and candle timestamp, rather than treating simultaneous candles across different assets as duplicates.

## AI specialist forecast scorecard
- Latest API snapshot: 7,066 resolved directional forecasts and 2,985 pending observations across horizons 1, 4 and 12 bars.
- 13 agents currently have directional score rows per horizon. None is rank-eligible: only 1–2 distinct UTC day blocks are present against the 30-block minimum.
- The displayed forecast diagnostics are not strategy PnL, do not include a complete execution-cost model, and do not authorize trades.

## Paper trading fleet / profitability
- `runtime/bot_registry.json` is an empty list; `runtime/bot_allocations.json` and `runtime/bot_ledger.sqlite3` are absent. The legacy `runtime/paper_ledger.sqlite3` has zero positions.
- Therefore there are currently no registered independent paper trading bots and no realized bot-fleet PnL to report. The 15 specialists are analytical forecasters, not automatically 15 trading bots. The Treasury panel now states this explicitly instead of implying a zero-profit result.
- Profitability remains `NOT_VALIDATED`; live trading and dispatch remain disabled.

## Verification
- Focused tests: 108 passed (`decision_history`, `journal_quality`, `mobile_server`, `prediction_journal`, paper performance and bot ledger suites).
- Python compilation, inline JavaScript `node --check`, and `git diff --check` passed.
- No commit or push was performed.
