# Mobile Predictor — 90-day multi-symbol OOS — 2026-12-02

**Status: RESEARCH_ONLY. Directional funding correction applied and all five symbols rerun.**

## Method
- Dataset: isolated clean Bitget USDT linear 15m history, 8,639 closed bars per symbol; 2026-09-02 20:30 UTC through 2026-12-01 20:00 UTC.
- All five datasets have zero missing 15m intervals and zero duplicate timestamps.
- Walk-forward: 3 non-overlapping folds per symbol; 3,000 training bars (warmup/context for fixed rule), 1,500 OOS test bars, 1,500 step; 32-bar trade horizon. No parameter fitting occurs in the training window.
- Execution assumptions: 5 bps fee per side, 2 bps slippage per side, estimated funding 1 bp per 8h. Positive funding debits longs and credits shorts.
- Ambiguous same-candle stop/target outcomes excluded; fixed rules, no fitted parameters.
- The displayed 95% interval is an exploratory moving-block bootstrap over the pooled trade sequence (2,000 resamples, block size 5 consecutive trades); it is not clustered by fold or calendar day.
- Historical spread is not modeled. Funding remains estimated, not timestamped settlements.

## Results

| Symbol | Folds | Trades | Win rate | Net expectancy (R) | PF | Total (R) | Positive folds | 95% block CI (R) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| BTCUSDT | 3 | 226 | 33.63% | -0.40024 | 0.5275 | -90.4535 | 0% | [-0.60185, -0.20659] |
| ETHUSDT | 3 | 207 | 42.03% | -0.13731 | 0.8019 | -28.4234 | 0% | [-0.31888, 0.04382] |
| SOLUSDT | 3 | 220 | 35.00% | -0.19806 | 0.7255 | -43.5740 | 0% | [-0.37972, -0.01923] |
| XRPUSDT | 3 | 226 | 35.40% | -0.26245 | 0.6573 | -59.3148 | 0% | [-0.44467, -0.08511] |
| DOGEUSDT | 3 | 222 | 34.23% | -0.27426 | 0.6389 | -60.8851 | 0% | [-0.44371, -0.09253] |

## Decision
- Review the corrected figures above; prior report values were superseded because funding direction was modeled incorrectly.
- A PF below 1 or negative expectancy is not a candidate for promotion.
- Cross-symbol results share the same calendar window and are not independent replications.
- No threshold tuning, agent reweighting, signal promotion, or live execution is authorized by this experiment.

## Limitations
- Funding is a flat signed estimate, not timestamped realized settlements.
- Historical spread/order-book impact is unavailable for this 90-day interval.
- The predictor is a heuristic score, not a calibrated probability.
- Bootstrap intervals are exploratory and may understate uncertainty because resampling is over trades, not independent market days or folds.
- `train_bars` provides historical context/warmup; the rule itself is fixed and is not trained.
- Results remain research-only; `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`.

Machine-readable results: `runtime/state/oos_90d/mobile_predictor_aggregate.json` and per-symbol `*_predictor_clean.json`.
