# Bybit Futures Risk-Tier Snapshot Integration — 2026-12-02

## Scope

This change connects the existing read-only Bybit linear-futures snapshot assembler to the exchange's public position risk-limit endpoint. It does not add order placement, account access, wallet balance reads, or live execution.

## Changes

- `BybitSnapshotAssembler.fetch()` now calls `fetch_position_tiers(symbol)` after retrieving candles, mark/index prices, funding and open interest.
- Exchange rows are normalized into provider-neutral `FuturesRiskTier` records.
- Preserved fields: tier ID, notional lower/upper bounds, maintenance-margin rate, initial-margin rate, maximum leverage, maintenance-margin deduction and source label.
- Snapshot records the local UTC retrieval timestamp for the tier response. The public endpoint does not provide an independently verified exchange timestamp, so this is explicitly a retrieval timestamp, not an exchange event timestamp.
- `FuturesSnapshotGate` rejects populated tiers without a timezone-aware retrieval timestamp, future-dated tiers, tiers older than 900 seconds, invalid deduction/IMR values, overlapping tiers and malformed ranges.
- Empty/failed tier responses fail closed; the assembler no longer silently emits a seemingly complete futures snapshot with an empty tier set.
- Existing isolated linear risk assessment remains the only supported liquidation calculator scope. Cross/portfolio margin is not implemented by this change.

## Validation

- Focused market-data, snapshot, futures-risk and mobile API tests: 134 passed.
- Full Android/Termux test suite: 1,056 passed in 60.45 seconds.
- Python compileall passed for changed modules.
- `git diff --check` passed.
- `core/exchange.py` unchanged: `DRY_RUN = True`, `LIVE_TRADING_ENABLED = False`.

## Limitations / next steps

- Risk-tier retrieval time is captured locally because the public tier endpoint does not expose a server timestamp in the adapter contract.
- Bybit snapshot now carries the tiers, but a separate position-size-to-tier resolver should select the applicable tier using the exchange's exact notional/contract semantics before liquidation calculations.
- The current risk assessor explicitly blocks Cross Margin and inverse contracts. Cross Margin requires account equity, all open positions/orders, maintenance-margin deductions, collateral haircuts and exchange account-level liquidation data; it must not be approximated with an isolated formula.
- Next work: tier-aware futures sizing and a dedicated isolated-vs-cross capability boundary, with tests. No thresholds were tuned against OOS outcomes.
