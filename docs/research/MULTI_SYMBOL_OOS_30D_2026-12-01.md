# 30-day multi-symbol OOS — 2026-12-01

**Status: RESEARCH_ONLY. Strategy: existing mobile_predictor, not ICT/VWAP/RSI.**

| Symbol | Trades | Win % | Expectancy R | PF | Total R | Positive folds |
|---|---:|---:|---:|---:|---:|---:|
| BTCUSDT | 70 | 40.0 | -0.05072 | 0.9171 | -3.5507 | 33.33% |
| DOGEUSDT | 69 | 33.33 | -0.19583 | 0.7187 | -13.5126 | 33.33% |
| ETHUSDT | 72 | 40.28 | -0.06287 | 0.8996 | -4.5267 | 33.33% |
| SOLUSDT | 71 | 42.25 | 0.07934 | 1.1293 | 5.6333 | 66.67% |
| XRPUSDT | 72 | 34.72 | -0.13928 | 0.7929 | -10.0278 | 33.33% |

Aggregate: **354 trades**, win rate **38.14%**, expectancy **-0.0734R**, PF **0.886**, total **-25.9845R**; positive symbols **1/5**.

## Dataset
- Bitget linear USDT perpetual; 15m; 2,879 closed candles per symbol.
- Window: approximately 30 days ending 2026-12-01 UTC.
- Three OOS folds per symbol (1,000 train / 500 test / 500 step / 32-bar horizon).
- Costs: 5 bps/side fee, 2 bps/side slippage, estimated 1 bp/8h funding.
- Data integrity checked for 15-minute gaps.

## Interpretation
- A 30-day sample is better than the prior 10-day sample but remains inadequate for production conclusions.
- No ICT/VWAP/RSI strategy comparison was run.
- Do not promote, auto-weight agents from these results, or enable live trading.
- Next work: obtain 3–6 months, historical funding, spread-aware execution and an independent A/B/C simulator.
