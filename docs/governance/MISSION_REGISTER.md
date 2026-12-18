# Atlas â€” Mission Register

- Project ID: ATLAS
- Project root: F:\TradingProjects\AtlasTrading-Git
- Baseline: Master Control Report 001, 2026-12-11
- Register status: INITIAL / REQUIRES OWNER AND EVIDENCE RECONCILIATION

## Status vocabulary
- NOT_STARTED
- IN_PROGRESS
- BLOCKED
- DEGRADED
- PASS
- FAIL
- ACCEPTED_WITH_LIMITATIONS
- HISTORICAL_REPORTED (historical claim not revalidated in this governance operation)

## Active mission inventory

| Mission ID | Mission | Initial status | Scope / acceptance evidence |
|---|---|---|---|
| ATL-001 | 15 Specialists and Consensus | HISTORICAL_REPORTED | Unique registration, evidence-family audit, duplicate evidence controls, deterministic family aggregation and disagreement handling. |
| ATL-002 | Chief Intelligence and Final Adjudicator | NOT_REVALIDATED | LONG, SHORT, WAIT, NO TRADE, INSUFFICIENT DATA; provenance, deterministic replay and no single-agent authorization. |
| ATL-003 | Futures Snapshot and Data Quality | NOT_REVALIDATED | Real source data, freshness, gaps, sequence, timestamps, symbol mapping and fail-closed quality gate. |
| ATL-004 | Futures Risk and Liquidation | NOT_REVALIDATED | Mark price, Decimal calculations, leverage/margin, liquidation distance, risk tiers and abstention. |
| ATL-005 | Paper Execution and Ledger | HISTORICAL_REPORTED | Paper-only order lifecycle, realistic fills, costs, funding, partial fills, idempotency, persistence and recovery. |
| ATL-006 | Backtesting and Performance | DEGRADED â€” historical limitations reported | Net performance after costs/funding/slippage, margin constraints, walk-forward, OOS, drawdown and robustness. |
| ATL-007 | Shared API and Adapter | DEGRADED â€” port/contract reconciliation required | Verify actual listener and configured port; versioned schema, provenance, timestamps, Decimal and health semantics. |
| ATL-008 | Dashboard and Monitoring | NOT_REVALIDATED | Actual service-backed status, Android remote-client connectivity, last source update and visible degraded/unknown states. |
| ATL-009 | Integration Acceptance | NOT_STARTED / DEPENDENCY_GATED | End-to-end contract, fault injection, kill switch, recovery, data lineage, risk abstention and paper simulation. |

## Known unresolved items
1. Reconcile documented API port 8766 with historical reference to 8767; do not change either without a separate approved task.
2. Verify whether Android dashboard port 8765 is a remote client of the Windows API or an independent legacy service.
3. Revalidate Agent independence, confidence calibration, margin/liquidation behavior and OOS evidence.
4. Preserve existing architecture; do not rebuild components merely because acceptance evidence is incomplete.

## Mission execution record
For every mission, record owner session, timestamps, exact scope, allowed/forbidden files, dependencies, commands, test exit codes, runtime evidence, files changed, limitations, risks, and acceptance reviewer.

## Change-control rule
No PASS without attributable evidence. Preserve historical reports and ledger records. Append dated status changes; do not erase prior results or redefine acceptance criteria after a failure.
