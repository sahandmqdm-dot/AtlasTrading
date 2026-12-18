# Atlas â€” Project Control

- Project ID: ATLAS
- Project root: F:\TradingProjects\AtlasTrading-Git
- Governance status: INITIALIZED â€” NOT AN ENGINEERING ACCEPTANCE
- Baseline: Master Control Report 001, 2026-12-11
- Execution mode: PAPER ONLY

## Mission
Manage the existing Atlas trading-research system without replacing its architecture: specialist analysis, Chief Intelligence, consensus, final adjudication, futures data quality, risk, paper execution, API, integrations, and Android/desktop dashboards.

## Scope and ownership
Atlas Project Control owns Atlas architecture planning, mission decomposition, dependency management, review of specialist-session evidence, and project-level acceptance recommendations. Atlas specialist sessions must remain confined to Atlas files unless an explicitly approved cross-project contract task says otherwise.

## Architecture areas
- 15 Specialist Agents and evidence-family classification
- Chief Intelligence, consensus, and final adjudicator
- Futures market snapshots and data-quality gates
- Futures risk, margin, and liquidation controls
- Paper execution, ledger, and lifecycle
- Backtesting and performance evaluation
- Shared API and external evidence adapters
- Dashboard, Android remote client, and operational monitoring
- Gemini or other research-assistant integrations

## Known baseline and limitations
The Master Control Report 001 records Atlas as DEGRADED and describes 15 specialists, Chief Intelligence, Consensus, Futures Risk, Paper Ledger, Backtesting, Gemini, Dashboard, and Shared API. These are reported structural capabilities, not proof of current runtime readiness.

The report lists API port 8766 and dashboard port 8501, while historical project context has also referenced Atlas API port 8767 and an Android dashboard on 8765. Treat port assignments as UNRESOLVED until checked against current configuration, listeners, and health endpoints. Do not change ports as part of this governance baseline.

Historical audits identified incomplete evidence independence, confidence calibration, margin/liquidation simulation, and out-of-sample validation. Prefer hardening and proving existing components over rebuilding them.

## Dependencies and boundaries
- Atlas owns its source code, databases, configuration, runtime, tests, and release lifecycle.
- APEX and ChartAnalyzer exchange data with Atlas only through approved versioned contracts and immutable/read-only snapshots.
- No direct access to another project's database.
- Atlas must not invent upstream source IDs, timestamps, hashes, or provenance.
- No Agent may independently authorize risk or execution.

## Safety and change control
- PAPER ONLY; no real orders or hidden live path.
- Preserve Kill Switch and fail-closed risk controls.
- Preserve historical ledgers and raw evidence.
- No service restart or process termination without a separately approved, targeted maintenance mission.
- No Git commit or push without explicit user authorization.
- No secrets in source, logs, or documentation.
- No changes outside the approved mission scope.

## Acceptance policy
A PASS requires reproducible tests and runtime evidence. Agent count or dashboard connectivity alone is not acceptance. DEGRADED, BLOCKED, NOT_READY, and UNKNOWN must remain visible. Performance claims require costs, funding, slippage, margin, and OOS evidence.

## Governance documents
- docs/governance/PROJECT_CONTROL.md
- docs/governance/MISSION_REGISTER.md

## Update protocol
Maintain this document through explicitly scoped governance changes. Preserve historical reports and record the source and timestamp for every status assertion.
