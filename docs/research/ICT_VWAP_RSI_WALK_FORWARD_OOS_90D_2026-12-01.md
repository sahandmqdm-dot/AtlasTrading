# ICT / VWAP / RSI — 90-day Walk-forward OOS (gap-free) — 2026-12-01

**Authoritative clean run. Earlier `research_90d_history.sqlite3` results are superseded because page-boundary gaps were detected.**

| Variant | Trades | Win % | Net expectancy (R) | PF | Total (R) | Positive symbols |
|---|---:|---:|---:|---:|---:|---:|
| A: ICT baseline | 325 | 33.23 | -0.5229 | 0.4775 | -169.9421 | 0/5 |
| B: ICT + VWAP | 168 | 31.55 | -0.58012 | 0.4386 | -97.4594 | 0/5 |
| C: ICT + VWAP + RSI | 103 | 37.86 | -0.3967 | 0.5691 | -40.8602 | 0/5 |

| Symbol | A expectancy | B expectancy | C expectancy |
|---|---:|---:|---:|
| BTCUSDT | -0.71875 | -0.97322 | -0.605 |
| ETHUSDT | -0.64909 | -1.03834 | -0.78244 |
| SOLUSDT | -0.65149 | -0.49498 | -0.35378 |
| XRPUSDT | -0.29551 | -0.22476 | -0.26426 |
| DOGEUSDT | -0.29644 | -0.23982 | -0.14391 |

## Data
- 43,195 closed Bitget linear 15m candles: 8,639 per symbol; 2026-09-02 20:30 UTC to 2026-12-01 20:00 UTC.
- 44 historical-candles pages per symbol; 89.979 days of coverage; zero missing 15m intervals, duplicates or mixed sources.

## Validation and execution
- 3 non-overlapping folds: 3,000 train / 1,500 test / 1,500 step.
- A = ICT sweep + MSS + FVG; B = A + cumulative VWAP side; C = B + RSI 50–70 long / 30–50 short.
- Next-bar open; 1x prior ATR(14) stop; 2R target; 32-bar horizon; fees 5 bps/side, slippage 2 bps/side, estimated funding 1 bp/8h. Same-bar stop/target collisions excluded.

## Interpretation
- All 15 symbol/variant OOS expectancy values are negative. No strategy is eligible for promotion.
- Variant C is least negative in aggregate but remains negative with PF below 1; RSI has not demonstrated positive edge.
- Only 3 folds and 90 days; symbols share the same market period and are correlated.
- Cumulative VWAP is not session-anchored. Funding is estimated; spread and order-book impact are not modeled.
- No hyperparameter search, no agent reweighting, no live trading.
