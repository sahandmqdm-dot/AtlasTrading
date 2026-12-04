# Correlation-Aware Portfolio Research Engine

This module is **research-only** and never submits or routes orders.

## Data contracts

- `analyze_strategy_returns`: mapping strategy names to `(timestamp, period_return)` rows.
- `analyze_regime_conditioned_risk`: same input plus mapping timestamps to externally assigned regime labels.
- Timestamps must be ISO-8601 with timezone; they are normalized to UTC.
- Returns are decimal period returns (e.g. `0.01` means +1%) and must be finite and greater than -100%.
- Duplicate normalized timestamps are rejected.
- All portfolio comparisons use strict timestamp intersection. Missing returns are never filled with zero.
- Weights, when supplied, must cover all strategy names exactly and are normalized to sum to 100%.

## Diagnostics

- Overall correlation matrix and high-correlation pair flags.
- Equal-weight vs inverse-volatility descriptive comparison.
- Regime-specific correlation matrices with sample floor.
- Rolling correlation matrices and diagnostic alerts: high correlation >= 0.80 and absolute correlation shift >= 0.30.
- Historical portfolio drawdown, worst period return, simultaneous negative-return count, empirical VaR/CVaR.

## Important limitations

- Thresholds are heuristics, not fitted or calibrated.
- Regime labels are externally supplied; this module does not validate classifier quality.
- Regime drawdown is calculated on the regime-filtered sequence, not a continuous portfolio equity curve.
- Historical VaR/CVaR are not forecasts and can fail in novel tail events.
- No transaction costs, slippage, funding, margin, liquidity, market impact, or liquidation simulation here.
- Correlation neighbor penalty is not covariance optimization or a portfolio risk guarantee.
- No live execution integration; `execution_enabled=False`, `advisory_only=True`.
