# Strategy Evaluation Contract — 2026-12-04

## Scope

Added `atlas.research.strategy_contract` as a typed boundary for normalizing existing research signal primitives. This is not a bot runtime and is not connected to dispatch, capital allocation, order construction, exchange clients, or the live execution path.

## Contract

Each `StrategyDefinition` declares an immutable strategy ID/version, feature version, evaluator, and non-duplicated evidence-family labels (`TREND`, `OSCILLATOR`, `STRUCTURE`, `PRICE_ACTION`, `VOLUME_FLOW`, `DERIVATIVES`). Evaluation requires a provenance-stamped feature snapshot with:

- timezone-aware `as_of` and `data_timestamp`;
- `data_timestamp <= as_of` (future data rejected);
- a 64-character SHA-256 dataset fingerprint;
- an exact feature-version match.

The evaluator receives a read-only mapping and must return the existing `StrategySignal` type. Output validation rejects unsupported sides, non-finite/out-of-range confidence, missing regime/reasons, and evaluator failures. A deterministic output fingerprint is calculated from strategy identity, input provenance, signal, and evidence families.

## Safety semantics

Every result is explicitly `RESEARCH_ONLY` with `execution_authorized=false`. No strategy is registered, enabled, dispatched, or assigned capital by this module. The fingerprint provides deterministic content identity, not a cryptographic signature, provenance attestation, or proof of profitability.

## Validation

Focused tests cover deterministic fingerprints, missing/mismatched provenance, future timestamps, naive timestamps, malformed evaluator outputs, evaluator exceptions, read-only context, evidence-family validation, and immutable results.

Command:

```bash
python -m pytest -q tests/test_strategy_contract.py tests/test_strategy_artifact_audit.py tests/test_bot_registration_cli.py tests/test_paper_edge_gate.py tests/test_adaptive_paper_capital.py
```

Result: **35 passed**. `py_compile` and `git diff --check` also completed with exit code 0.

## Next gate

Before connecting any candidate to the paper fleet, build a strategy-specific feature builder that stamps point-in-time provenance from the actual source rows, then replay it through chronological OOS folds with source-specific fees, slippage, funding, and dataset hashes. Existing generic feature dictionaries must not be retroactively treated as verified point-in-time snapshots.
