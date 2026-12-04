# Mobile Predictor — 90-day cost and direction diagnostics — 2026-12-02

**Status: DESCRIPTIVE_ONLY. No regime/direction filter is promoted.**

## Pooled cost decomposition

| Trades | Gross expectancy | Execution cost | Funding cost (signed) | Net expectancy | PF |
|---:|---:|---:|---:|---:|---:|
| 1101 | 0.00073R | 0.25744R | 0.00001R | -0.25672R | 0.6617 |

The pooled gross expectancy is effectively flat (+0.00073R), while modeled round-trip fee/slippage consumes about 0.25744R per trade on average. Even scaling execution cost down from 7 bps/side to fee-only 5 bps/side leaves an estimated pooled net expectancy around -0.183R before any spread/impact. This indicates the predictor does not show a meaningful gross edge in this sample; execution costs then deepen the loss. The near-zero pooled funding average is a signed net across long and short positions, not an absence of funding debits/credits.

## Direction decomposition

| Side | Trades | Gross expectancy | Execution cost | Funding cost | Net expectancy | PF |
|---|---:|---:|---:|---:|---:|---:|
| LONG | 481 | -0.11383R | 0.28425R | 0.00821R | -0.40629R | 0.5069 |
| SHORT | 620 | 0.08961R | 0.23665R | -0.00635R | -0.14069R | 0.8013 |

Short trades have positive pooled gross expectancy (+0.08960R), but average execution cost is 0.23660R; the resulting net expectancy remains negative (-0.14070R). Long trades are already negative before costs (-0.11380R gross) and deteriorate to -0.40630R net. These are diagnostic slices, not evidence that a short-only strategy will generalize.

## Regime decomposition

| Regime | Trades | Gross expectancy | Execution cost | Net expectancy | PF |
|---|---:|---:|---:|---:|---:|
| TRANSITION | 650 | -0.04325R | 0.27315R | -0.31625R | 0.5953 |
| TREND | 451 | 0.06411R | 0.23480R | -0.17093R | 0.7646 |

Neither regime is net profitable. TREND is less negative than TRANSITION, but this is an in-sample descriptive split and must not be used as a filter without a new untouched holdout.

## Per-symbol summary

| Symbol | Trades | Gross expectancy | Avg execution cost | Net expectancy | PF |
|---|---:|---:|---:|---:|---:|
| BTCUSDT | 226 | -0.02732R | 0.37273R | -0.40024R | 0.5275 |
| ETHUSDT | 207 | 0.13020R | 0.26642R | -0.13731R | 0.8019 |
| SOLUSDT | 220 | 0.00879R | 0.20749R | -0.19806R | 0.7255 |
| XRPUSDT | 226 | -0.04252R | 0.22023R | -0.26245R | 0.6573 |
| DOGEUSDT | 222 | -0.05540R | 0.21909R | -0.27426R | 0.6389 |

## Decision
- Do not tune thresholds or restrict the strategy to shorts/trending regimes based on these same 90 days.
- Next valid experiment: freeze a revised hypothesis, specify execution/holding rules before viewing outcomes, and evaluate on a later untouched time window with timestamped funding and spread snapshots.
- Until then the Predictor remains research-only; no agent weight or live execution changes.

Machine-readable breakdown: `runtime/state/oos_90d/mobile_predictor_cost_diagnostics.json`.
