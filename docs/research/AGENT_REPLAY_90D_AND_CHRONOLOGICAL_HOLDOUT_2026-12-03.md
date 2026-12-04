# 15-Specialist Replay — 90-Day History and Chronological Holdout

**Run date:** 2026-12-03  
**Mode:** Research-only / paper-only / DRY_RUN  
**Symbols:** BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, DOGEUSDT  
**Timeframe:** 15m  
**Weights changed:** No  
**Live order routes:** Disabled

## 1. Dataset and provenance

- Each symbol contains 8,639 consecutive 15-minute candles from 2026-09-02 20:30 UTC through 2026-12-01 20:00 UTC.
- Candle source for all five symbols is `bitget`.
- There are no internal 15-minute timestamp gaps. The count is one candle below a complete 90-day grid at the dataset boundaries.
- Each symbol has 270 persisted funding records from `bitget`; 269 timestamps exactly match candle timestamps. The replay engine applies funding only at exact matching candle timestamps while a position is open.
- Order-book snapshots begin on 2026-12-02 and do not overlap the 90-day candle period. L2/order-book execution costs are therefore **not** included.
- This is an OHLCV + exact-timestamp funding replay, not a reconstruction of all 15 specialists' complete live evidence. Derivatives, liquidation, order-flow, sentiment and L2 streams are not historically replayed here.

## 2. Full-history replay

Run command:

```bash
python scripts/android/run_agent_replay.py --output runtime/reports/agent_replay_90d.json
```

| Symbol | Trades | Net PnL | Gross PnL | Fees | Funding | Win rate | Profit factor |
|---|---:|---:|---:|---:|---:|---:|---:|
| BTCUSDT | 1,176 | -246.296 | -128.972 | 117.587 | -0.2631 | 22.02% | 0.393 |
| ETHUSDT | 1,074 | -247.259 | -139.973 | 107.387 | -0.1013 | 23.65% | 0.454 |
| SOLUSDT | 1,061 | -216.317 | -110.053 | 106.085 | 0.1793 | 25.73% | 0.541 |
| XRPUSDT | 999 | -203.905 | -103.799 | 99.883 | 0.2227 | 27.63% | 0.576 |
| DOGEUSDT | 1,078 | -255.502 | -147.563 | 107.788 | 0.1507 | 25.23% | 0.522 |
| **Total** | **5,388** | **-1,169.278** | **-630.361** | **538.729** | **0.1883** | — | — |

All five symbols have negative net PnL and profit factor below 1 under the current fixed-notional entry/exit logic and modeled fees/slippage.

## 3. Chronological last-third diagnostic

The last 2,879 candles form the evaluation segment, with the first 5,760 candles retained as pre-evaluation history for indicator warm-up. Of those 2,879 candles, 2,878 are evaluated because the final candle cannot generate a next-open entry. First evaluated candle: **2026-11-01 20:30 UTC**.

Run command:

```bash
python scripts/android/run_agent_replay.py --start-index 5760 --output runtime/reports/agent_replay_chronological_last30d.json
```

| Symbol | Trades | Net PnL | Gross PnL | Fees | Funding | Win rate | Profit factor |
|---|---:|---:|---:|---:|---:|---:|---:|
| BTCUSDT | 359 | -67.976 | -32.204 | 35.889 | -0.1169 | 26.46% | 0.558 |
| ETHUSDT | 350 | -80.742 | -45.783 | 34.988 | -0.0293 | 24.57% | 0.545 |
| SOLUSDT | 329 | -59.111 | -26.173 | 32.890 | 0.0475 | 29.18% | 0.641 |
| XRPUSDT | 332 | -72.747 | -39.469 | 33.187 | 0.0905 | 29.82% | 0.575 |
| DOGEUSDT | 370 | -99.840 | -62.777 | 36.990 | 0.0727 | 25.41% | 0.473 |
| **Total** | **1,740** | **-380.415** | **-206.406** | **173.944** | **0.0645** | — | — |

This is a time-sliced chronological diagnostic, not pristine OOS: strategy logic or parameters may have been selected after inspecting the full dataset. No model fitting or weight update was performed during this run.

## 4. Specialist coverage and forward-outcome diagnostics

Across the five-symbol last-third diagnostic, all 15 specialists were evaluated on every symbol (14,390 evaluations per agent across the five symbols). Only seven specialists emitted directional predictions in this OHLCV + funding replay:

| Specialist | Directional coverage | Forward-label samples | Accuracy |
|---|---:|---:|---:|
| market_regime | 56.78% | 8,133 | 47.36% |
| trend_analysis | 53.95% | 7,726 | 46.96% |
| price_action | 52.17% | 7,479 | 48.16% |
| support_resistance | 46.03% | 6,584 | 56.23% |
| volume_analysis | 25.05% | 3,590 | 48.36% |
| technical_analysis | 22.27% | 3,193 | 54.43% |
| market_structure | 7.69% | 1,104 | 43.75% |

`funding_rate`, `liquidation_analysis`, `open_interest`, `order_flow`, `portfolio_manager`, `risk_management`, `sentiment`, and `volatility` produced HOLD-only coverage in this replay. This reflects the limited historical input packet and must not be interpreted as a general live-agent capability assessment.

Forward-label accuracy is directional correctness after a five-candle horizon; it is not trade expectancy, net profitability, or evidence that changing consensus weights will improve returns. Research weights remain informational and are not applied.

## 5. Drawdown limitation

The replay uses `fixed_quote_notional` as both per-trade notional and the baseline passed to a realized-trade drawdown helper. It does not enforce an account-capital constraint or bankruptcy stop. Consequently, historical drawdown values above 100% are not valid account-equity drawdowns. The report now records `account_drawdown_valid: false`, labels the value as `max_drawdown_pct_notional_baseline`, and the Streamlit panel warns against treating it as live risk.

Do not use these drawdown percentages for position sizing, risk limits, or live readiness. A separate account-equity simulation with explicit initial capital, equity-based sizing, liquidation/stop-out behavior, and intrabar execution assumptions is required.

## 6. Engineering validation and runtime

- Full repository test suite: **1,154 passed**.
- Focused Replay / performance / regime reliability tests after the latest code changes: **26 passed**.
- Python compilation checks passed for the Replay engine, Streamlit app, and Android CLI.
- `git diff --check` passed.
- Android dashboard was restarted after a stale/non-listening server process was detected. Health endpoint returned `status=online`, `dry_run=true`, `live_trading_enabled=false`, `order_execution_routes=false`, and Basic Auth configured.
- Verified dashboard LAN address at the time of this run: `http://192.168.1.103:8765` (Basic Auth required; IP can change after network changes).
- No Git commit or push was performed. Existing uncommitted project work was preserved.

## 7. Required next steps

1. Correct account-equity simulation: explicit initial equity, equity-aware sizing, capital/margin constraints, stop-out and liquidation rules; only then publish account Max DD.
2. Add realistic execution costs using time-aligned L2/trades and spread/impact estimates. Do not backfill recent order-book data into older periods.
3. Build a full evidence replay only after timestamped OI, funding, liquidation, order-flow and sentiment data are available for the same historical window.
4. Keep specialist weights frozen until a pre-registered walk-forward experiment has a genuinely untouched future holdout, costs, funding and stability checks.
5. Investigate entry/exit expectancy and fee drag before attempting to tune the consensus vote threshold.

**Safety invariant:** Paper-only, `DRY_RUN=True`, no live order routes, no credential exposure, Kill Switch retained.
