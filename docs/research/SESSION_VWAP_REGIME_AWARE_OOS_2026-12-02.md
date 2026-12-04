# Session VWAP + Regime-Aware OOS — 2026-12-02

## Method
- Dataset: isolated clean Bitget USDT linear 15m history, 8,639 closed candles per symbol, five symbols.
- OOS: 3 non-overlapping folds per symbol (3,000 train / 1,500 test / 1,500 step); signals use completed bars only and next-bar-open entry.
- VWAP: daily UTC session anchor, reset at 00:00 UTC; the anchor is fixed, not optimized.
- Funding: realized Bitget settlement records (270 events/symbol). Fees 5 bps/side; slippage 2 bps/side.
- Spread: not modeled because snapshots do not cover the historical test interval.
- Regime at entry: computed from the completed prefix only using the existing ADX/DI + ATR-percentage classifier. It is advisory metadata, not a trade filter.
- Per-regime results with fewer than 20 trades are explicitly marked descriptive/insufficient. Symbols share market periods and are correlated.

## A/B/C results by symbol
| Symbol | Variant | Trades | Win rate | Expectancy (R) | PF | Total (R) |
|---|---:|---:|---:|---:|---:|---:|
| BTCUSDT | A | 68 | 35.29% | -0.7087 | 0.39 | -48.1918 |
| BTCUSDT | B | 40 | 40.0% | -0.65865 | 0.4069 | -26.3458 |
| BTCUSDT | C | 34 | 38.24% | -0.73391 | 0.3617 | -24.9529 |
| ETHUSDT | A | 62 | 29.03% | -0.64426 | 0.3992 | -39.9441 |
| ETHUSDT | B | 37 | 32.43% | -0.55838 | 0.4608 | -20.6601 |
| ETHUSDT | C | 32 | 34.38% | -0.45656 | 0.528 | -14.61 |
| SOLUSDT | A | 65 | 26.15% | -0.64708 | 0.3567 | -42.0603 |
| SOLUSDT | B | 35 | 25.71% | -0.67695 | 0.338 | -23.6932 |
| SOLUSDT | C | 30 | 30.0% | -0.56855 | 0.4152 | -17.0566 |
| XRPUSDT | A | 65 | 38.46% | -0.28998 | 0.6655 | -18.8488 |
| XRPUSDT | B | 42 | 30.95% | -0.4798 | 0.518 | -20.1517 |
| XRPUSDT | C | 38 | 31.58% | -0.45956 | 0.5313 | -17.4635 |
| DOGEUSDT | A | 65 | 36.92% | -0.29072 | 0.6682 | -18.897 |
| DOGEUSDT | B | 36 | 30.56% | -0.47936 | 0.5053 | -17.2568 |
| DOGEUSDT | C | 31 | 29.03% | -0.52685 | 0.4645 | -16.3323 |

## Descriptive combined results (correlated symbols; not independent evidence)
| Variant | Trades | Win rate | Expectancy (R) | PF | Total (R) |
|---|---:|---:|---:|---:|---:|
| A | 325 | 33.23% | -0.51675 | 0.4819 | -167.9422 |
| B | 190 | 32.11% | -0.56899 | 0.4462 | -108.1077 |
| C | 165 | 32.73% | -0.54797 | 0.4585 | -90.4153 |

## Regime breakdown
Only regime buckets with at least 20 trades are eligible for cautious descriptive comparison. These counts pool correlated symbols, so they are not independent samples.

### Variant A
| Regime | Trades | Expectancy (R) | PF | Total (R) | Sample status |
|---|---:|---:|---:|---:|---|
| RANGE_OR_UNCLEAR | 195 | -0.68433 | 0.3718 | -133.4449 | minimum met (descriptive) |
| TRENDING_DOWN | 76 | -0.01482 | 0.9796 | -1.1262 | minimum met (descriptive) |
| TRENDING_UP | 48 | -0.63285 | 0.4033 | -30.3768 | minimum met (descriptive) |
| VOLATILITY_COMPRESSION | 3 | -0.7571 | 0.2902 | -2.2713 | insufficient (<20) |
| VOLATILITY_EXPANSION | 3 | -0.24103 | 0.7019 | -0.7231 | insufficient (<20) |

### Variant B
| Regime | Trades | Expectancy (R) | PF | Total (R) | Sample status |
|---|---:|---:|---:|---:|---|
| RANGE_OR_UNCLEAR | 135 | -0.69315 | 0.3664 | -93.5749 | minimum met (descriptive) |
| TRENDING_DOWN | 26 | 0.26276 | 1.4227 | 6.8317 | minimum met (descriptive) |
| TRENDING_UP | 22 | -0.61382 | 0.4021 | -13.504 | minimum met (descriptive) |
| VOLATILITY_COMPRESSION | 5 | -1.08697 | 0.1459 | -5.4348 | insufficient (<20) |
| VOLATILITY_EXPANSION | 2 | -1.21286 | 0.0 | -2.4257 | insufficient (<20) |

### Variant C
| Regime | Trades | Expectancy (R) | PF | Total (R) | Sample status |
|---|---:|---:|---:|---:|---|
| RANGE_OR_UNCLEAR | 125 | -0.62104 | 0.4107 | -77.63 | minimum met (descriptive) |
| TRENDING_DOWN | 20 | 0.22639 | 1.3488 | 4.5279 | minimum met (descriptive) |
| TRENDING_UP | 14 | -0.76082 | 0.2733 | -10.6514 | insufficient (<20) |
| VOLATILITY_COMPRESSION | 5 | -1.08697 | 0.1459 | -5.4348 | insufficient (<20) |
| VOLATILITY_EXPANSION | 1 | -1.22693 | 0.0 | -1.2269 | insufficient (<20) |

## Decision
- No A/B/C variant has positive aggregate expectancy in the five-symbol OOS set.
- The dominant regime bucket is generally RANGE_OR_UNCLEAR and its expectancy is negative across variants.
- Some trend buckets show positive point estimates, but most have fewer than 20 trades; these are not evidence of a stable regime-specific edge.
- Do not promote strategies, alter agent weights, or enable live execution from these results.
- Next research gate: continue collecting contemporaneous order-book snapshots; validate regime stability on a new untouched time period; only then test regime-conditioned rules with fixed, pre-registered thresholds.

All results are RESEARCH_ONLY. DRY_RUN=True; LIVE_TRADING_ENABLED=False.

### Notable regime observation (hypothesis only)
- Pooled TRENDING_DOWN bucket: variant B had 26 trades, +0.26276R expectancy, PF 1.4227; variant C had 20 trades, +0.22639R expectancy, PF 1.3488.
- This is not a validated edge: the observations come from the same five correlated assets and overlapping market era; the classifier and thresholds were not independently validated on a fresh holdout. It must not be used as a live filter or weight update.
