# Adaptive Strategy and Horizon Policy v1

## Decision
Atlas must not apply one fixed prediction expiry to scalping, intraday, swing and position strategies. Horizon policy is expressed in chart bars and converted to seconds using the active timeframe.

## Safety and statistical rules
- The horizon profiles in `atlas/trading/strategy_horizon.py` are research priors, not empirically validated ETA forecasts.
- The policy does not populate `expected_time_min_seconds` or `expected_time_max_seconds`. Those fields remain unset until an estimator is calibrated and validated on timestamped out-of-sample target-hit observations.
- Strategy selection is fail-closed. It requires matching market regime, valid data, out-of-sample evidence, at least 30 observations, transaction costs included in expectancy, positive net expectancy, positive lower confidence bound, and drawdown within the configured limit.
- No candidate passing every gate means WAIT.
- Selection is research-only and does not authorize paper or live orders.
- Extreme volatility requires a separate validated horizon model; the default policy is not silently shortened or lengthened.

## Initial bar profiles (unvalidated priors)
| Strategy | Min holding bars | Max holding bars | Expiry bars |
|---|---:|---:|---:|
| Micro scalping | 1 | 3 | 5 |
| Scalping | 2 | 6 | 8 |
| Intraday | 2 | 8 | 12 |
| Momentum | 3 | 12 | 18 |
| Swing | 4 | 24 | 36 |
| Position | 12 | 48 | 72 |

These profiles scale with the selected chart timeframe. For example, an 8-bar scalping expiry on a 1-minute chart is 8 minutes, while on a 15-minute chart it is 2 hours. This is an expiry policy, not a prediction that the target will be reached in that time.

## Promotion requirements
Before a profile can become an actual time forecast, collect immutable signal issue timestamps, target-specific hit timestamps, expiry timestamps, stop-before-target outcomes, ambiguous OHLC bars, and execution costs. Evaluate each strategy/timeframe/regime separately using walk-forward splits and confidence intervals. Do not promote profiles with sparse samples or regime leakage.



## Signal Journal multi-target extension (2026-12-14)
- Added `signal_targets` as a normalized child table so TP1 and TP2 have independent expected timing windows, expiry, hit timestamps, elapsed time, timing status and error metrics.
- Existing single-target rows are migrated additively as TP1. Existing trade outcome fields remain intact.
- `SignalStore.record(..., targets=[...])` accepts target dictionaries with key, price, and optional per-target ETA window/expiry. Existing callers remain compatible and produce TP1.
- `evaluate_targets(signal_id, candles)` evaluates each target independently. Stop-before-target is recorded, and a candle that crosses both stop and target is marked AMBIGUOUS rather than guessed.
- Added target-specific history and timing statistics. These remain separate from trade win-rate and gross-R metrics.
- Strategy Lab now displays journal counts and timing metrics. It explicitly reports an empty journal; the upstream live prediction producer is still not connected.
- No ETA is fabricated. A calibrated expected-time window must come from a separately validated model before a target can be scored EARLY/ON_TIME/LATE.


## Final Signal Producer and Target Journal Bridge

- The dashboard now sends a signal to `SignalStore` only when Chief Intelligence returns `PAPER_CANDIDATE`, data quality passes, the independent adjudicator and weighted consensus agree, the strategy scenario is READY, and the Futures risk report is allowed with NORMAL/WARNING status and matching symbol/direction.
- TP1 and TP2 are stored as separate target records. The existing single-target compatibility field remains TP2.
- Signal issue time is anchored to the close boundary of the last confirmed candle, not dashboard rerender time. Duplicate rerenders are idempotent; an opposite-side decision for the same candle is not stored as a second prediction.
- No ETA interval or target expiry is invented. Until a calibrated timing model exists, target hits are classified as `HIT_UNSCORED`.
- Historical target evaluation requires the first post-signal candle and an uninterrupted timeframe sequence. If the first candle is missing or any interval is gapped, the evaluator refuses to infer whether a stop/target occurred in the missing path.
- This journal records research/paper candidates only. `execution_authorization` remains `NONE`; it does not submit or authorize orders.
