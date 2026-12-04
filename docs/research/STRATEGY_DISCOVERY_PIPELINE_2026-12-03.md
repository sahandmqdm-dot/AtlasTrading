# Atlas Strategy Discovery Pipeline — 2026-12-03

## Objective

Build one auditable path from immutable strategy definitions to costed out-of-sample evidence, regime-aware fleet ranking, and the paper-only Chief/Fleet edge gate. A directional signal is not proof of a profitable strategy.

## Changes in this iteration

- Added `candidates_from_registry()` and `rank_registered_strategy_fleet()` in `atlas/research/strategy_fleet.py`. Fleet ranking can now consume the immutable SQLite Strategy Registry directly.
- Registry evidence is not fabricated or backfilled. The adapter carries only recorded OOS/cost flags, dataset fingerprints, net expectancy, drawdown, profit factor, trade count, and recorded regime metadata.
- The research orchestrator now records actual OOS regime labels derived from fold `regime_summary` into each evaluation record. `UNKNOWN` is excluded; missing regime evidence remains missing and blocks regime coverage.
- Hardened `paper_edge_gate` against boolean-as-integer counts, non-finite numeric values, malformed/unhashable regime values, and invalid thresholds.
- Added regression tests for registry-to-ranker integration and fail-closed malformed evidence.

## Promotion and routing policy

A candidate remains research-only until it has at least three independent costed OOS evaluations, at least three recognized market regimes, positive mean net expectancy, net profit factor above one, at least 60% positive evaluations, and mean drawdown no greater than 10R. Candidate identity and version must exactly match the Chief decision. The edge gate never authorizes live execution.

## Current limitations

- Regime coverage is only as good as regime labels recorded by the OOS trade/fold pipeline. No labels are inferred from a symbol name, strategy label, or current market snapshot.
- The current forward execution-cost collector is recording Bitget top-of-book snapshots for BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, and DOGEUSDT. After the Android restart, the active collector resumed with five successful symbols per cycle and zero failures at the observed checkpoint; its current heartbeat is recorded in `runtime/state/execution_costs/collector_state.json`. This is forward evidence only; it does not repair historical L2 gaps or establish fills/slippage for every venue and order size.
- Historical OOS findings remain negative or insufficient for strategy promotion. No strategy is declared profitable by this change and no paper order is opened by the research adapter.

## Verification

- Focused integration and gate tests: 35 passed.
- Full repository test suite: 1,185 passed.
- Python compile checks passed for the changed research and gate modules.
- `git diff --check` passed.
- Android collectors and dashboard process remained active at verification time.

## Safety

`DRY_RUN=True`, paper-only execution, Kill Switch, no Binance, no live order route, no credentials in code/logs, and no automatic commit/push remain unchanged.
