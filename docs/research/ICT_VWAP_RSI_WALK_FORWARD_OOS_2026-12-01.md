# ICT / VWAP / RSI — Walk-forward OOS — 2026-12-01

**Status: RESEARCH_ONLY. Three variants evaluated with identical execution assumptions.**

| Variant | Trades | Win % | Net expectancy (R) | PF | Total (R) | Positive symbols |
|---|---:|---:|---:|---:|---:|---:|
| A: ICT baseline | 100 | 24.0 | -0.57197 | 0.4025 | -57.1974 | 0/5 |
| B: ICT + VWAP | 44 | 22.73 | -0.66462 | 0.3553 | -29.2432 | 0/5 |
| C: ICT + VWAP + RSI | 28 | 21.43 | -0.70283 | 0.3295 | -19.6792 | 0/5 |

| Symbol | A expectancy | B expectancy | C expectancy |
|---|---:|---:|---:|
| BTCUSDT | -0.35632 | -0.9831 | -0.72787 |
| ETHUSDT | -0.61761 | -0.73547 | -0.82815 |
| SOLUSDT | -0.98404 | -0.90339 | -1.30819 |
| XRPUSDT | -0.37599 | -0.22983 | -0.13088 |
| DOGEUSDT | -0.53077 | -0.65636 | -0.58797 |

## Protocol
- Bitget USDT linear 15m; 2,879 closed candles per asset; ~30 days; zero 15m gaps.
- 3 non-overlapping folds per symbol: 1,000 training bars, 500 test bars, 500 step. Signal evidence uses only candles before next-open entry.
- A = liquidity sweep + MSS + FVG; B = A + cumulative VWAP side; C = B + RSI 50–70 long / 30–50 short.
- Shared execution: next-bar open, 1x prior ATR(14) stop, 2R target, 32-bar horizon; fees 5 bps/side, slippage 2 bps/side, estimated funding 1 bp/8h. Same-bar SL/TP collisions excluded.

## Interpretation
- All 15 symbol/variant combinations have negative OOS expectancy. None is eligible for promotion.
- C has the least negative aggregate result, but remains negative and trades fewer times; this is not evidence that RSI adds edge.
- The sample is only 30 days, symbols are correlated, and block-bootstrap intervals are wide.
- Cumulative VWAP is used, not a session-anchored VWAP. Funding is estimated; spread and order-book impact are not modeled.
- No hyperparameter search was performed. No agent weights or live-trading permissions were changed.
