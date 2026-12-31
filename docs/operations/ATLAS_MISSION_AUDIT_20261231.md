# ATLAS Mission Audit — 2026-12-31

**Snapshot time:** 2026-12-31 16:05 UTC (approximately)  
**Scope:** VPS collector/transfer, Windows SSoT, PIT 168h, API/consumer wiring, dashboard, backup/recovery, GitHub release readiness.  
**Safety mode:** paper/read-only only. No live trading, private exchange credentials, wallet access, order submission, data repair, backfill, or source-row deletion performed.

## Executive status

| Area | Status | Evidence / blocker |
|---|---|---|
| VPS Margin collector | Operational | One Margin collector process; six symbols recently healthy; watchdog reports data ages around 4–6 seconds. |
| Clock Authority | Chrony synchronized; event evidence incomplete historically | Stratum 3; system offset about 0.57 ms; RMS offset about 0.30 ms; root dispersion about 1.28 ms; leap status Normal. |
| Incremental transfer | Operational, not 30-second SLA | Cron every 5 minutes with flock; recent batches ACK/read-back verified; a historical superseded batch is not represented in the current VPS ACK ledger. |
| Windows Receiver | Healthy | v2 health on Tailscale address port 8790; transactional import mode. Scheduled Task is AtLogOn, not a Windows Service. |
| Windows SSoT DB | SQLite quick_check OK | About 11.53 GB; custom schema migrations and metadata at version 3. PRAGMA user_version remains 0 and is not the application schema authority. |
| PIT 168h | NOT_CERTIFIED | Minimum symbol coverage 90.0992%; all six symbols below 98%; historical lineage missing; longest internal gap 55,390 seconds. |
| APEX | Tests pass; runtime connection blocked | 404 tests passed, 1 skipped. APEX has no configured ATLAS_API_TOKEN / Atlas URL in its current process environment; AtlasEvidenceCollector.from_env() fails closed. |
| ChartAnalyzer | Tests pass; runtime wiring blocked | Backend tests exited 0. Spot config points at 127.0.0.1:8773, which is not listening. Futures provider is okx_linear; Atlas Futures overview is disabled by default. |
| Stitch Dashboard | Preview only | Port 8505 serves Stitch design assets. No operational dashboard listener on 8502. Existing untracked NiceGUI prototype hardcodes a different historical DB path and four IRT symbols; do not launch it as the Margin6 dashboard. |
| Backup / restore | NOT_VERIFIED | Backup manifest is old (2026-12-23) and lists snapshots from 2026-12-19/20, not the current 11.53 GB SSoT. No current restore test performed. |
| GitHub release | NOT_READY | AtlasTrading local worktree has 80 dirty entries; APEX clean; ChartAnalyzer PR #84 is a large draft and not mergeable. No Main merge performed. |

## Phase A — system and version audit

### Windows

- Central DB: `F:\TradingProjects\AtlasTrading-Git\runtime\atlas_market_data.sqlite3`, approximately 11.53 GB.
- Read-only `PRAGMA quick_check`: `ok`.
- `schema_migrations`: versions 1, 2, 3 present; `market_data_meta.schema_version=3`; source code declares `SCHEMA_VERSION=3`.
- `PRAGMA user_version=0`; the application uses its own migration table and metadata, so this value alone is not a schema mismatch.
- Free space at audit: C: about 10.39 GB; F: about 6.03 GB.
- Receiver health: v2, `transactional_import`, port 8790, healthy. Scheduled task `AtlasVPSInboxReceiver` is configured for user logon (not proven as pre-login startup).
- API v1 health was available on ports 8766 and 8767 and advertised `nobitex-margin-event-analytics.v1`; responses reported `dry_run=true` and `live_trading_enabled=false`.
- Additional local API instances on 8768, 8769, 8770 and 8781 came from a separate checkout and advertised a different capability set. Treat these as extra/dev instances, not as the canonical API endpoint.
- Port 8771 is a separate Orderbook Shadow service and reports `RUNNING_NOT_PIT_CERTIFIED`; it is not the Margin6 SSoT.
- Port 8505 is a static Stitch design preview. No listener was found on 8502.

### VPS

- Ubuntu 24.04 environment; root filesystem 38 GB total with about 26 GB free; memory available about 1.0 GiB; no swap configured.
- Chrony is running and synchronized. Latest observed values: Stratum 3, offset approximately 0.568 ms, RMS offset approximately 0.299 ms, root dispersion approximately 1.278 ms, leap status Normal.
- VPS source DB `state/edge_events.sqlite3`: approximately 7.04 GB; read-only `PRAGMA quick_check` returned `ok`.
- One Nobitex Margin collector process was observed for BTCUSDT, ETHUSDT, ZECUSDT, SOLUSDT, XRPUSDT and NEARUSDT.
- Watchdog runs every minute. Recent log entries report HEALTHY, with per-symbol data ages around 4–6 seconds.
- Collectors and quality/health bridges are primarily cron-managed; only cron and chrony appeared as relevant active systemd services. The Margin collector has an @reboot start and a five-minute lock-guarded supervisor entry.
- Transfer exporter runs every five minutes under `flock`; source rows remain retained.

## Phase B — transfer reliability

- Recent transfer batches have valid SHA-256, transactional import ACK and read-back hashes. The latest observed batch `nobitex-margin6-20261231T160002Z-e5346190` imported 636 events and was acknowledged at `2026-12-31T16:00:28.308322Z`.
- VPS ACK DB snapshot: 35 transfer batches and 195,698 acknowledged event IDs at the later audit read. No `.upload.part` files were found; 37 manifests existed.
- Windows central receipt history: 970 receipts / 7,098,920 imported events across the full receipt table.
- The current PIT report lists 36 in-window batches / 219,090 receipted events. A 23,976-event batch (`nobitex-margin6-20261231T144329Z-e5b4699c`) exists in Windows central receipts but is absent from the current VPS ACK DB; its spool manifest is marked `SUPERSEDED`. This is a ledger reconciliation item, not evidence of source deletion. Source retention remains intact.
- Batch creation-to-ACK latency across 35 ledger batches: P50 8.20 s, P95 99.27 s, P99 286.85 s, maximum 22,909.25 s (the maximum includes historical catch-up/backlog). These are batch-start-to-ACK measurements, not per-event end-to-end latency.
- The five-minute scheduler alone prevents a 30-second event-to-Windows SLA. A low-latency worker/timer design is required; the production scheduler was not changed during this audit.
- Historical logs contain earlier network failures and HTTP 422 duplicate-event conflicts. Recent batches are succeeding; the older failures remain in the audit trail.

## Phase C — collector and clock

- Current Margin collector and watchdog were healthy at the audit snapshot.
- Recent rows in Windows from 2026-12-31 10:00–16:00 UTC had complete raw payload JSON, raw payload hash and clock evidence for rows that were present. Order Book rows in that six-hour query begin only at 13:18:05 UTC; this does not mean six hours of continuous Order Book coverage.
- No historical payload or timestamp repair was performed. No source rows were deleted.

## Phase D — PIT 168h diagnostic

Latest report:
`reports/pit/NOBITEX_MARGIN6_FIRST_PIT_OUTPUT_20261231T155957Z.json`

- Window: 2026-12-24 15:59:57.487 UTC through 2026-12-31 15:59:57.487 UTC.
- Expected cadence: 10-second buckets; 60,480 expected buckets per symbol.
- Status: `NOT_READY_FAIL_CLOSED`; PIT certification false; risk/action permissions false; monitoring-only true.

| Symbol | Distinct buckets | Coverage |
|---|---:|---:|
| BTCUSDT | 54,496 | 90.1058% |
| ETHUSDT | 54,492 | 90.0992% |
| ZECUSDT | 54,512 | 90.1323% |
| SOLUSDT | 54,565 | 90.2199% |
| XRPUSDT | 54,538 | 90.1753% |
| NEARUSDT | 54,533 | 90.1670% |

- Longest internal gap: 55,390 seconds (about 15.4 hours).
- No backfill rows were counted.
- Across 599,147 event rows in the report window, 569,031 lacked raw-payload hash and clock-evidence IDs; the raw payload archive table had zero rows.
- The older C: partition reports no clock-evidence-ID column. Newer rows in the F: partition have complete lineage, but this does not retroactively certify historical rows.
- The report's `missing_margin_risk_inputs` object shows zero missing for MARK_PRICE/RISK_TIER/FUNDING/FUNDING_RATE while its blockers say dedicated feeds are absent. A direct six-hour event-kind query found no rows of those four kinds. Treat that field as internally inconsistent and not as proof of feed availability until its semantics are corrected.
- Coverage is below 98% for every symbol; PIT eligibility remains NOT_CERTIFIED. No trading permission is granted.

## Phase E — consumer compatibility

### APEX-Quant

- Local branch `main`, commit `155a67dfd2b6cea5afd233260282ae7f5956ebdd`, clean and synchronized with `origin/main`.
- Tests: 404 passed, 1 skipped.
- APEX defaults its Atlas source URL to `http://127.0.0.1:8766`, matching the healthy Atlas API. However, `ATLAS_API_TOKEN`, `APEX_ATLAS_API_URL` and `APEX_MARKET_DATA_PROVIDER` were unset in the current environment; no APEX .env file was present. A real `AtlasEvidenceCollector.from_env()` attempt failed closed because a strong bearer token was missing.
- Do not copy or reuse another application's secret without an explicit credential-scoping decision. Provision a dedicated read-only APEX credential or update the authentication contract.

### ChartAnalyzer

- Local branch `feature/windows-native-runtime`, commit `87af64126f0756e36ada372b04927051a9fe91c0`, clean and synchronized with its remote branch.
- Backend test command exited 0; one skip appeared in progress output.
- Its .env config sets `MARKET_DATA_PROVIDER=atlas_gateway_spot`, `ATLAS_GATEWAY_URL=http://127.0.0.1:8773`, and `FUTURES_MARKET_DATA_PROVIDER=okx_linear`. Port 8773 was not listening; port 8010 was also not listening.
- `ATLAS_FUTURES_OVERVIEW_ENABLED` is absent, so the code default is false. The Atlas canonical Futures adapter exists, but it is not enabled by current configuration. The configured Futures provider remains direct OKX.
- Consumer integration is therefore not operationally verified. Wire ChartAnalyzer to the supported Atlas contracts and ensure Margin data remains primary; external Futures should only be confirmation.

## Phase F — Stitch Dashboard

- Port 8505 serves the existing Stitch design preview only.
- No operational listener was found on 8502.
- The untracked `atlas_nicegui_dashboard.py` references a historical bundle database path and symbols BTCIRT/ETHIRT/SOLIRT/XRPIRT, not the current Margin6 SSoT and symbols. A matching test file was not found at the referenced test path. It was not launched.
- Integrate the existing Stitch pages against live Atlas read-only APIs; do not reuse this stale prototype or replace it with a mock dashboard.

## Phase G — backup and recovery

- The checked backup manifest is dated 2026-12-23 and lists snapshots from 2026-12-19/20, roughly 5.18–5.72 GB. It is not a backup of the current 11.53 GB central DB.
- Current local free space is below the size of the central DB on both C: and F:. VPS has more free space, but no current backup was created or restore-tested in this audit.
- Release remains blocked on a current consistent backup, SHA-256 verification, and a restore test on a separate destination.

## Phase H — GitHub and version synchronization

| Repository | Local state | GitHub state |
|---|---|---|
| AtlasTrading | Branch `preserve/local-uncommitted-20261230`, HEAD `ac2ed56579cbe3fb5540cd7e2cdee387b067a7df`, 80 dirty entries | Default branch `main`; open draft PRs #3, #4, #5 |
| APEX-Quant | `main` at `155a67df`, clean | Default `main`; no open PRs found |
| ChartAnalyzer | `feature/windows-native-runtime` at `87af6412`, clean | Draft PR #84 open; current head SHA `87af6412`, base SHA `3baa4314`, `mergeable=false` |
| Atlas-Ecosystem | No local working copy found in the checked workspace paths | Remote repository exists; default branch `main`; no open PRs found |

ChartAnalyzer PR #84 remains high risk. A fresh GitHub compare of its current head `87af64126f0756e36ada372b04927051a9fe91c0` against base `3baa4314dd434c9ab5125dc22ff13e965c6d5e43` reports 373 commits ahead, 0 behind, 300 changed files (123 added, 4 modified, 173 removed), 11,965 additions and 11,991 deletions. The PR body still contains an older comparison snapshot. Its required deletion inventory, feature parity, clean-environment test matrix, security review and migration/rollback evidence are not complete. Do not merge it.

The AtlasTrading local worktree contains user changes and untracked files. They were not staged, reset, cleaned, committed or pushed. Any publication from this audit is documentation-only on a dedicated branch; no Main merge is authorized.

## Immediate next actions

1. Reconcile the superseded 23,976-event receipt against the VPS ACK/cutoff ledger and add an explicit idempotency/recovery test.
2. Design and test a 30-second transfer worker under the existing lock; change the production scheduler only after confirming no overlap and obtaining the required operational approval.
3. Correct the PIT report's feed-availability semantics; keep historical lineage gaps unmodified and PIT NOT_CERTIFIED.
4. Configure a dedicated read-only APEX credential and activate its Atlas source adapter.
5. Wire ChartAnalyzer to Atlas event/market contracts; remove the dead 8773 dependency or implement its documented contract; enable Atlas Futures confirmation only after runtime tests.
6. Replace the stale NiceGUI data path with the current Atlas API and integrate the existing Stitch design.
7. Create a current consistent backup and complete a separate restore test.
8. Resolve the stale Atlas API health capability assertion, rerun full tests, and publish reviewed code changes only in isolated branches/PRs.

**Final safety state:** `DRY_RUN=true`, `PAPER_ONLY=true`, `live_trading_enabled=false`, `execution_authorized=false`, `MONITORING_ONLY=true`. PIT remains `NOT_CERTIFIED`.
