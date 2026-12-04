# ICT / VWAP / RSI matched A-B-C — 30-day multi-symbol experiment

**Status: RESEARCH_ONLY. This is a first-pass simulator, not production evidence.**

Shared execution: next-bar open; stop 1x prior ATR(14); target 2R; 32-bar maximum hold; fee 5 bps/side; slippage 2 bps/side; estimated funding 1 bp/8h. Same-bar SL/TP collisions are excluded.

## Aggregate results
| Variant | Trades | Win % | Net expectancy (R) | PF | Total (R) | Positive symbols |
|---|---:|---:|---:|---:|---:|---:|
| A: ICT baseline | 184 | 26.63 | -0.59413 | 0.4036 | -109.32 | 0/5 |
| B: ICT + VWAP | 94 | 25.53 | -0.69002 | 0.3507 | -64.862 | 0/5 |
| C: ICT + VWAP + RSI | 64 | 31.25 | -0.53807 | 0.4537 | -34.4368 | 0/5 |

## Per-symbol expectancy (R)
| Symbol | A: ICT | B: ICT+VWAP | C: ICT+VWAP+RSI |
|---|---:|---:|---:|
| BTCUSDT | -0.57626 | -1.15121 | -0.8215 |
| ETHUSDT | -0.77978 | -0.77804 | -0.68542 |
| SOLUSDT | -0.80165 | -0.62151 | -0.63137 |
| XRPUSDT | -0.38339 | -0.17171 | -0.0188 |
| DOGEUSDT | -0.4456 | -0.70023 | -0.5644 |

## Interpretation
- The experiment uses one month of 15m candles and one continuous cumulative VWAP anchor; this is not session VWAP.
- All variants share the same signal timing, ATR stop, 2R target, maximum hold and estimated costs.
- B and C are nested filters on A; fewer trades are expected and do not by themselves imply better quality.
- All results remain research-only. The sample is too short and cross-symbol observations are correlated.
- Historical funding, actual spread, order-book impact and exchange-specific fee tiers are not yet modeled.
- A/B/C comparison is not a parameter optimization exercise; no thresholds were tuned on this sample.
- No agent weights or trading permissions should be changed from these results.
