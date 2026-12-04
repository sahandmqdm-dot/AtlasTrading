# Dashboard Paper Performance Integrity Audit — 2026-12-03

## Scope
Added a read-only aggregate for the paper bot fleet and surfaced it in the Android Treasury dashboard. This does not change order routing, execution, account permissions, DRY_RUN, or the kill switch.

## Displayed metrics
- Allocated virtual capital: shown only when every bot has a valid allocation.
- Realized net PnL: aggregated from closed BotLedger trades.
- Open MTM net PnL: shown only when every open bot position has a fresh, complete mark.
- Combined PnL: realized net plus open MTM; suppressed when marks or ledger inputs are incomplete.
- Fees and funding: aggregated only when all bot summaries provide both values.
- Closed trade count and open position count: incomplete values remain N/A.
- Fleet-level win rate, expectancy, profit factor and closed-equity drawdown are sourced from the chronological BotLedger summary, not averaged across bots.
- Infinite profit factor is labeled as no losing trades in the current sample, not as a finite performance score.
- Sharpe/Sortino remain unavailable until a timestamped portfolio return series exists.
- Registry IDs are reconciled against ledger bot IDs; orphaned ledger identities invalidate fleet totals instead of silently omitting trades.

## Cost-basis caveats
- Closed BotLedger PnL includes entry/exit fees, accrued funding and adverse slippage embedded in fill prices.
- Open-position MTM deducts entry fee and accrued funding, but does not reserve estimated exit fee or exit slippage. The dashboard labels the combined value as pre-open-exit-costs.
- Stale or missing marks suppress open MTM and combined PnL.
- Empty or incomplete fleet data is not converted into zero.
- Profitability validation remains NOT_VALIDATED. This panel is accounting telemetry, not evidence of a profitable strategy.

## Files
- `atlas/ui/paper_performance.py`: conservative Decimal-based aggregation and completeness gates.
- `mobile_server.py`: adds `performance_summary` to the read-only `/api/bot-fleet` response and renders the aggregate KPI panel.
- `tests/test_dashboard_paper_performance.py`: aggregation, stale marks, missing costs, empty fleet and missing position count cases.

## Verification
- `pytest tests/test_dashboard_paper_performance.py tests/test_bot_ledger.py`: 31 passed.
- `py_compile mobile_server.py atlas/ui/paper_performance.py`: passed.
- Inline dashboard JavaScript `node --check`: passed.
- `git diff --check`: passed.

## Runtime caveat
At audit time the Android server process identity was verified as PID 3191, but neither loopback port 8765 nor the previously reported LAN address 192.168.1.103 responded. Android Wi-Fi IP discovery returned no usable address; a bounded UDP route probe reported source address 22.101.170.203 and could not reach either public DNS or the previous private gateway. This is consistent with a mobile/VPN route rather than a verified local Wi-Fi LAN. The server was not restarted, rebound to 0.0.0.0, or killed because doing so could expose the authenticated dashboard on an unintended network. Recheck Wi-Fi and bind to the verified private LAN interface before publishing a dashboard URL.
