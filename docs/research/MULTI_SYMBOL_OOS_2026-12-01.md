# Multi-symbol OOS report — 2026-12-01

**Status: RESEARCH_ONLY. Strategy: existing mobile_predictor, not ICT/VWAP/RSI.**

| Symbol | Trades | Win % | Net expectancy (R) | Net PF | Total (R) | Positive folds |
|---|---:|---:|---:|---:|---:|---:|
| BTCUSDT | 20 | 25.0 | -0.5423 | 0.3502 | -10.8461 | 0.0% |
| DOGEUSDT | 22 | 18.18 | -0.67513 | 0.2619 | -14.853 | 0.0% |
| ETHUSDT | 20 | 35.0 | -0.44493 | 0.3898 | -8.8985 | 0.0% |
| SOLUSDT | 17 | 35.29 | -0.14894 | 0.7521 | -2.532 | 50.0% |
| XRPUSDT | 17 | 41.18 | 0.04154 | 1.0706 | 0.7062 | 50.0% |

Aggregate: **96 trades**, win rate **30.21%**, expectancy **-0.37941R**, PF **0.4913**, total **-36.4234R**; positive symbols **1/5**.

## Data and assumptions
- Bitget linear USDT, 15m, 999 completed candles per symbol; 2026-11-21 10:00 UTC to 2026-12-01 19:30 UTC.
- Two non-overlapping OOS folds per symbol; 500 train bars, 200 test bars, 32-bar horizon.
- Fees 5 bps/side, slippage 2 bps/side, estimated funding 1 bp/8h.
- All five datasets had zero missing intervals, gaps or duplicate timestamps.

## Interpretation
- Aggregate results are negative. No strategy promotion is permitted.
- These are not 96 independent samples: assets are exposed to the same market period.
- This is not a test of ICT/VWAP/RSI; a separate historical signal simulator and matched A/B/C execution model are still required.
- Extend history to multiple months, include real historical funding/spread and run regime-separated validation before any claim of edge.
