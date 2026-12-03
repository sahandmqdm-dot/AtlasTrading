# Futures isolated-margin liquidation assessment

`atlas.risk.futures_margin` estimates liquidation distance only for linear contracts in isolated-margin mode.

## Required inputs

- Exact contract symbol and multiplier.
- Quantity step, minimum quantity and maximum leverage.
- Maintenance-margin tier matching the position notional, including MMR, tier deduction and maximum leverage.
- Entry price, leverage, additional isolated margin and a fresh exchange Mark Price.
- Mark Price source and receive timestamps.

The calculator rejects stale or symbol-mismatched Mark Price, unsupported cross margin, quantity-step violations, tier mismatches and leverage above the supplied tier limit. It never invents a maintenance tier or substitutes Last Price.

## Model boundary

For position quantity `Q`, contract multiplier `C`, entry `E`, leverage `L`, additional isolated margin `A`, maintenance rate `m` and tier deduction `D`:

- Initial margin: `IM = Q * E * C / L + A`
- Long estimate: `P_liq = (Q * E * C - IM - D) / (Q * C * (1 - m))`
- Short estimate: `P_liq = (Q * E * C + IM + D) / (Q * C * (1 + m))`

This deduction convention must match the source exchange's tier specification. Do not reuse a tier from another exchange or contract.

## Explicitly not modeled

- Cross-margin shared wallet equity and other positions.
- Inverse contracts.
- Funding debits/credits after entry.
- Liquidation fees, insurance-fund rules, ADL and exchange-specific price adjustments.
- Tier transitions caused by position aggregation or account-level exposure.

Until the exchange-specific adapter supplies verified contract/tier metadata and omitted mechanics are reconciled against the exchange's own calculator, this output is a research estimate, not an execution or liquidation guarantee. Atlas remains paper-only and no order is submitted by this module.