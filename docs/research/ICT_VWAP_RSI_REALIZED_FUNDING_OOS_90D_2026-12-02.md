# ICT / VWAP / RSI — 90-day OOS with realized funding — 2026-12-02

**Status: RESEARCH_ONLY. Realized Bitget funding settlements; historical spread is not modeled because no 90-day order-book archive exists.**

| Variant | Trades | Win % | Net expectancy (R) | PF | Total (R) | Positive symbols |
|---|---:|---:|---:|---:|---:|---:|
| A: ICT baseline | 325 | 33.23 | -0.51675 | 0.4819 | -167.9422 | 0/5 |
| B: ICT + VWAP | 168 | 31.55 | -0.57229 | 0.4439 | -96.1442 | 0/5 |
| C: ICT + VWAP + RSI | 103 | 37.86 | -0.38969 | 0.5755 | -40.1379 | 0/5 |

| Symbol | A expectancy | B expectancy | C expectancy | Funding events |
|---|---:|---:|---:|---:|
| BTCUSDT | -0.7087 | -0.95894 | -0.5894 | 270 |
| ETHUSDT | -0.64426 | -1.03262 | -0.77469 | 270 |
| SOLUSDT | -0.64708 | -0.49054 | -0.35139 | 270 |
| XRPUSDT | -0.28998 | -0.21762 | -0.25595 | 270 |
| DOGEUSDT | -0.29072 | -0.23198 | -0.13989 | 270 |

## Realized funding data
- 270 Bitget funding settlements per symbol; 1,350 total; all fetched over 3 pages per symbol.
- Observed settlement timestamps: 2026-09-03 08:00 UTC through 2026-12-02 00:00 UTC.
- Funding sign is directional: positive funding is a debit for longs and credit for shorts; negative funding reverses this.
- No synthetic events are inserted. A trade is charged only for realized settlements strictly after entry timestamp and through exit timestamp.

## Previous estimated-funding comparison
| Variant | Estimated expectancy (R) | Realized-funding expectancy (R) |
|---|---:|---:|
| A | -0.5229 | -0.51675 |
| B | -0.58012 | -0.57229 |
| C | -0.3967 | -0.38969 |

## Interpretation
- All 15 symbol/variant OOS expectancy values remain negative; none of the five symbols is positive for any variant.
- Realized funding changes net results materially versus a flat 1 bp / 8h estimate; this confirms why funding must be timestamped and direction-aware.
- Spread is not retroactively estimated from current books. The 90-day test remains incomplete on execution costs until historical spread data exists.
- Current order-book snapshots are now archived forward-only. The collector script is `scripts/android/collect_execution_costs.py`; suggested cadence 30 seconds.
- 3 non-overlapping OOS folds per symbol; correlated symbols and short sample still limit inference.
- Cumulative VWAP is not session-anchored. No parameter tuning, agent reweighting, strategy promotion or live trading.
