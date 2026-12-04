# Strategy Artifact Audit — 2026-12-03

## Result

The repository contains three identifiable strategy-related artifacts, but none currently qualifies as a standalone, immutable, evidence-backed paper bot. The audit utility `scripts/android/audit_strategy_artifacts.py` fingerprints source and test files and checks declared callable names. It is an inventory tool only; it does not run tests, certify profitability, create manifests, or authorize registration.

| Artifact | Current classification | Why it is not promotable |
|---|---|---|
| `atlas/backtesting/strategies.py` | Signal primitives | Four context-driven signal functions and a suite evaluator exist, with unit tests. They are not a complete bot lifecycle or separately costed OOS strategy identity. |
| `atlas/research/ict_vwap_rsi.py` | Research only | The detector explicitly emits research evidence, not a `TradeSignal` or order command. Its companion backtest is research evidence, not a promotion certificate. |
| `atlas/trading/mobile_predictor.py` | Research model | It is used by a walk-forward research backtest, but no immutable bot manifest and matching edge evidence are bound to a fleet profile. |

## Provenance snapshot

The audit command reported all declared entrypoints and test files present. It produced SHA-256 fingerprints for each source artifact and its listed test files. Those hashes prove only the bytes observed at audit time; they do not prove test success, test coverage, dataset integrity, or a trading edge.

## Fleet status and policy

- `runtime/bot_registry.json` remains empty unless separately verified otherwise.
- Paper eligibility count from this inventory is zero.
- Do not register these research artifacts as operational bots merely because their source hashes are known.
- Promotion still requires a stable strategy interface, immutable versioned artifact, passing tests, reproducible dataset fingerprint, independent costed OOS evaluations across regimes, and exact identity binding into the paper edge gate.
- The adaptive capital advisor remains read-only and should return no allocation recommendation without that evidence.

## Next implementation boundary

The next valid engineering step is to define a small, typed strategy interface and wrap one selected research candidate behind it, without enabling dispatch. Then bind its exact source/config version and dataset/evaluation provenance to the OOS pipeline. Selection of the candidate must be based on existing evidence, not on the fact that its code is easiest to wrap.

## Safety

This audit is read-only. It does not modify the bot registry, ledger, allocation, exchange connectivity, or execution state. Paper-only / `DRY_RUN=True`, no Binance, Kill Switch, and no live order route remain required.
