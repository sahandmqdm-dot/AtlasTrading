# Unified Decision Contract Audit — 2026-12-19

## Scope and safety

Read-only audit of Atlas' 15 deterministic specialists, persisted adjudicator history, directional/scenario output journal, Signal Journal, APEX-Quant decision journal, ChartAnalyzer prediction journal, and the NiceGUI candidate. No collector, risk, account, order, or Git state was changed. No market data was deleted or rewritten.

## 1. Atlas 15-specialist contract

The runtime registry returns exactly 15 specialists:

1. `market_regime`
2. `trend_analysis`
3. `technical_analysis`
4. `price_action`
5. `market_structure`
6. `support_resistance`
7. `volume_analysis`
8. `order_flow`
9. `open_interest`
10. `funding_rate`
11. `liquidation_analysis`
12. `volatility`
13. `sentiment`
14. `risk_management`
15. `portfolio_manager`

All 15 implement the same `AgentResult` contract:

- `agent`
- `side`: `LONG | SHORT | HOLD`
- `score`: bounded directional score
- `eligible`
- `veto`
- `reasons[]`

The history serialization additionally stores `execution_ms` per specialist. The contract does **not** contain Entry, Stop Loss, TP1, TP2, prediction expiry, or a market-data snapshot identity. Price levels are produced by a separate directional/scenario engine and must not be inferred from agent votes.

## 2. Atlas persisted history and engine outputs

Read-only database: `runtime/decision_history.sqlite3`.

- `adjudicator_history`: 6,984 records; 7 latest symbol/timeframe pairs.
- Every inspected history record had the complete 15-agent roster with 15 unique names.
- Historical adjudicator states: 5,312 `INCONCLUSIVE`, 1,090 `VETO`, 582 `DECIDED`.
- Historical sides: 6,402 `HOLD`, 320 `SHORT`, 262 `LONG`.
- All 7 latest symbol/timeframe records were stale at audit time. Latest record timestamp was 2026-12-18 09:28 UTC.
- `adjudicator_engine_outputs`: 4 rows only. They reference history IDs 1, 77, 88 and 99, but their analysis-run identity does not link to the corresponding history context under the dashboard's audit-run/hash checks. Therefore 0 engine-output rows are currently accepted as linked to the latest history set.
- The separate Signal Journal (`runtime/state/signals.sqlite3`) contains 0 signal rows.

The engine-output journal schema can persist directional output and two-sided scenario plans, including Entry, Stop, TP1, TP2 and R:R. Those are research/paper scenario values, not order permission.

## 3. Other engine contracts

### APEX-Quant

- One persisted decision row at audit time: XAUUSD LONG, confidence 0.61.
- It contains 15 APEX-specific `agent_results`, not the same 15 Atlas specialist identities.
- Evidence source is `DEMO_ONLY`; record age was about 267.6 hours.
- `snapshot_id` is absent. Paper-risk field was true, but dashboard execution authorization remains false.
- It is a separate journal and cannot be fused with Atlas' BTC swap history.

### ChartAnalyzer

- 60 most recent prediction rows inspected across Ramzinex ETHIRR, BTCIRR and USDTIRR.
- All 60 have `market_type=spot` and `gate=NO_TRADE`.
- 12 rows contain persisted stop/target-like plan fields, but the trade gate remains NO_TRADE.
- No inspected row contains a shared `snapshot_id`.
- Latest record's raw P(up) calibration is `learning_warmup` with 0 calibration samples. Raw P(up) must not be represented as calibrated confidence.
- Q10/Q50/Q90 are forecast quantiles, not TP1/TP2.
- These spot-only outputs are not futures trade signals.

## 4. Unified Decision Engine contract

Added `atlas.analysis.unified_decision.build_unified_decision`.

A cross-engine decision is emitted only when all evidence rows agree on:
- canonical symbol, timeframe, market type and horizon;
- one identical, non-empty `snapshot_id`;
- verified source lineage;
- explicit timezone-aware `available_at` and `expires_at`;
- unexpired/fresh evidence;
- at least two distinct engines with supported directions.

The engine fails closed for missing/mismatched snapshots, missing/unknown scope fields (including an explicit non-empty horizon), missing lineage, unproven availability/expiry, stale data, instrument/timeframe/horizon mismatch, abstention, or direction conflict. It never averages prices or invents Entry/Stop/targets. A bracket, if valid, is copied only from the designated primary Atlas record and is validated for LONG/SHORT price ordering.

Every output hard-codes:
- `risk_authorized=false`
- `execution_authorized=false`

## 5. Current live result

Current persisted evidence does not meet the cross-engine prerequisites:

- Atlas latest records are stale; current engine outputs are not accepted as linked.
- APEX has no snapshot ID and is stale/demo-only.
- ChartAnalyzer has no snapshot ID, is spot-only, and all inspected trade gates are NO_TRADE.
- No shared availability/expiry contract is present across the journals.

Expected current Unified Decision Engine result: `INSUFFICIENT_DATA`; no unified LONG/SHORT or brackets should be displayed as current trade candidates. This is a data/evidence limitation, not a dashboard rendering failure.

## 6. NiceGUI and database-load validation

- NiceGUI candidate: `127.0.0.1:8502`; HTTP 200.
- Existing Streamlit fallback: `127.0.0.1:8501`; retained.
- Read-only central market DB: 5,308,702,720 bytes (~4.94 GiB).
- Forced NiceGUI snapshot load: 508.4 ms wall time; reported query time 463.2 ms.
- The snapshot returned 12 bounded market series, a 5,000-row quality sample and a 2,000-row collection-error sample.
- The dashboard opens SQLite with `mode=ro` and `PRAGMA query_only=ON`; it does not run full fact-table COUNTs or full-file integrity scans.
- Snapshot cache is 15 seconds; quality/error sample cache is 900 seconds.
- NiceGUI dashboard tests before the Unified Decision Engine addition: 9 passed.

## 7. Collector concurrency acceptance

Not passed.

- Collector process PID 8472 exists, but watchdog reports `RUNNING_UNVERIFIED`.
- Collector logs repeatedly report `CLOCK_AUTHORITY_HTTP_503` and `timestamp_ingestion_allowed=false`.
- Read-only database samples showed no increase in latest candle/trade/orderbook/quality timestamps during the observation window.
- Therefore this session proves the dashboard can read the multi-GB database while the Collector process exists, but does **not** prove concurrent successful writes. Do not mark concurrency PASS until the Clock-Gate attestation is valid and new persisted rows are observed during dashboard refresh.

## 8. Next acceptance gates

1. Validate/repair Clock Authority HTTP attestation without bypassing the gate.
2. Prove Collector writes resume and advance while NiceGUI refreshes, with no SQLite lock errors or collector restart.
3. Persist shared `snapshot_id`, source lineage, `available_at`, and expiry in Atlas/APEX/ChartAnalyzer adapters.
4. Add adapter tests for every source; then enable cross-engine consensus only for fully linked, fresh evidence.
5. Keep Streamlit on port 8501 until NiceGUI and concurrent-write acceptance both PASS.

No commit or push was performed.


## 9. Revalidation after dashboard consolidation (2026-12-19 UTC)

This section supersedes earlier point-in-time database counts above where they differ. No database rows were changed during this revalidation.

### Persisted source contracts and current records

- Atlas `AgentResult` roster remains the 15 roles listed in section 1. Latest inspected history row has all 15 unique roles, but its decision is `HOLD / INCONCLUSIVE`, its data is stale, and the context has no `snapshot_id`, `available_at`, `expires_at`, or `lineage_verified` fields.
- APEX's separate 15-agent roster in the observed decision payload is: `adversarial_analyst`, `breakout_bot`, `derivatives_analyst`, `liquidity_analyst`, `macro_analyst`, `mean_reversion_bot`, `momentum_analyst`, `price_action_analyst`, `scalping_analyst`, `sentiment_analyst`, `structure_analyst`, `trend_analyst`, `trend_following_bot`, `volatility_analyst`, and `volume_flow_analyst`. Per-agent contract: `agent_id`, `action`, `confidence`, `family`, `evidence[]`, `rationale`, `limitations[]`, `abstain_reason`, `created_at`. The observed APEX payload has no shared snapshot/timeframe/market-type/horizon/expiry fields and its evidence source is `DEMO_ONLY`.
- ChartAnalyzer contract remains prediction/forecast oriented: raw `p_up`, quantiles, verdict, gate, plan JSON and calibration metadata. The latest inspected record is Spot / `NO_TRADE`; calibration is `learning_warmup` with zero samples; its plan contains no Entry/Stop/TP bracket.
- Current read-only re-query of `adjudicator_engine_outputs` returned **0 rows** (the earlier audit noted 4). This discrepancy is not explained by this audit; the current file state is the 0-row result. The engine code does call `save_engine_outputs` for new runs, but no fresh eligible analysis run has yet been observed to populate the extension.
- Current Atlas history count is 6,984; the latest stored timestamp remains 2026-12-18 09:28 UTC. Seven latest symbol/timeframe pairs are surfaced. Signal Journal has 0 rows.
- Current APEX journal has 1 row dated 2026-12-08 with 15 APEX agents. ChartAnalyzer has 60 prediction rows.

### Consolidated decision board

The dashboard now produces one row per distinct instrument/timeframe/market-type/horizon group, with state, side, source count, sources, snapshot, Entry, Stop, TP1, TP2, derived R:R (only when a verified bracket exists), bracket status, and fail-closed reason. Repeated historical rows from the same engine and exact scope are de-duplicated so they cannot count as extra votes. The raw per-engine evidence table remains available separately. No aggregate confidence is manufactured.

Current live adapter result after de-duplication: 41 source observations, 41 groups, 0 ready cross-engine groups; 8 groups are `NOT_COMPARABLE` because required scope fields (notably horizon/timeframe/market type) are missing or unknown, and 33 groups are `UNLINKED` because the shared snapshot is absent. No unified side or price levels are emitted.

### Updated performance and test checks

- 5.3 GB market database: four forced snapshot loads took 526 ms, 655 ms, 512 ms, and 541 ms; each returned 12 bounded series.
- The initial 20-second read-only window showed no writes. This was superseded by the later 35-second live concurrency test in section 9, during which all four market tables advanced.
- Separate isolated SQLite WAL stress fixture: 30 writer commits interleaved with 24 dashboard read cycles completed with no lock/query errors. This validates the read-query pattern under concurrent WAL writes, but it does not replace the live Collector acceptance test.
- At this intermediate point the watchdog was `RUNNING_UNVERIFIED` because its attestation was stale. The existing-process attestation was later refreshed after a genuine Clock Gate PASS; subsequent writes and the later re-block are documented in sections 9-10.
- Both `127.0.0.1:8501` (Streamlit fallback) and `127.0.0.1:8502` (NiceGUI candidate) returned HTTP 200 during validation.
- Targeted suite after the consolidated decision table and source de-duplication: **54 passed**, 3 third-party `vbuild` deprecation warnings.

### Remaining acceptance gates

1. Stabilize the Windows/Clock Authority offset so the existing policy produces consecutive PASS cycles; do not lower the tolerance or force an unreviewed time step.
2. Run a fresh Atlas analysis and verify that the append-only engine-output journal is populated and hash-linked to the exact adjudicator history row.
3. Extend Atlas/APEX/ChartAnalyzer adapters with a shared snapshot, canonical instrument, timeframe/horizon, availability/expiry and lineage contract before enabling cross-engine LONG/SHORT fusion.
4. Keep Streamlit on port 8501 until sustained Clock Gate PASS, Collector health, and NiceGUI acceptance all remain stable.

No collector restart, market-data mutation, risk permission change, live-order path, commit, or push was performed.


## 9. Final implementation and runtime addendum

- Added the fail-closed Unified Decision Engine to the NiceGUI evidence view. It reads 68 raw persisted rows (Atlas 7, APEX 1, ChartAnalyzer 60), then deduplicates to 41 latest-per-source-scope observations and 41 instrument/timeframe/market-type/horizon groups; 8 are NOT_COMPARABLE (Atlas/APEX lack a recorded horizon) and 33 are UNLINKED (no shared snapshot). 0 groups qualify for cross-engine LONG/SHORT. The current result remains `INSUFFICIENT_DATA`.
- The Clock Authority panel now reads the live `/api/v1/market-data/clock-authority/ingestion-gate` response. It no longer treats a local cycle's `timestamp_ingestion_allowed` field as proof that the full ingestion gate is open.
- Final expanded relevant test run: 54 passed, 3 dependency deprecation warnings. Python compile checks passed.
- Final read-only load check on the 4.94 GiB database: about 945 ms wall time / 586.7 ms reported query time; cached repeat about 0.007 ms with the 15-second snapshot cache.
- Updated NiceGUI service on port 8502 returns HTTP 200 and includes the Unified Decision Engine. Streamlit on port 8501 remains running under its original owner PID 25292.
- During a 35-second live concurrency window, the NiceGUI endpoint returned HTTP 200 and all four market tables advanced: candles, trades, orderbook snapshots and quality reports. The latest 100 collection-error rows contained no DatabaseError. This proves concurrent reads/writes while the clock gate was PASS.
- Clock-gate recovery was transient. At 2026-12-19 20:31:35 UTC the gate passed (offset -65.309 ms, uncertainty 91.813 ms), the existing Collector PID 8472 resumed writes without restart, and a fresh attestation was issued through the launcher's existing-process verification path. The watchdog then reported `RUNNING_HEALTHY` / `READY`.
- A later cycle at 20:34:14 UTC returned `BLOCKED` with `CLOCK_OFFSET_OUT_OF_TOLERANCE` and `CLOCK_AUTHORITY_STABILITY_QUORUM_PENDING`; the latest watchdog status is `CLOCK_AUTHORITY_BLOCKED`, with one existing worker PID 8472 and no automatic kill/restart. The gate is correctly fail-closed. Do not lower its tolerance to force collection.
- Therefore: NiceGUI + database-load + concurrent-write tests PASS when the gate is open; sustained Collector health is **not yet stable** because the independent clock policy continues to cross its offset tolerance.
- No commit, push, deletion, or live-order change was made.


## 10. Scope-count and gate-state clarification

- The 68 figure is the raw number of persisted source rows. The engine intentionally deduplicates historical rows to the newest record per source/instrument/timeframe/market-type/horizon scope, leaving 41 normalized observations. This prevents old predictions from being counted as extra votes.
- The latest 41 groups are 8 `NOT_COMPARABLE` (Atlas/APEX do not persist a comparable horizon) and 33 `UNLINKED` (ChartAnalyzer lacks a shared snapshot ID). There are no unified decisions.
- The latest observed Clock Authority gate is again `BLOCKED`: cycle 2026-12-19 20:35:33 UTC, with `CLOCK_OFFSET_OUT_OF_TOLERANCE` and `CLOCK_AUTHORITY_STABILITY_QUORUM_PENDING`. Windows W32Time reported root dispersion around 300 ms. No forced time step or policy-threshold reduction was attempted; a normal W32Time /resync /rediscover was later issued and is documented in section 11.
- Watchdog currently reports `CLOCK_AUTHORITY_BLOCKED` with the original Collector PID 8472 still present. The Collector successfully resumed and wrote data while the gate was PASS, then returned to fail-closed blocking when the gate closed again. This confirms safe gating, but not sustained collection availability.


## 11. Watchdog live-gate refresh and W32Time recovery attempt

- Updated watch-nobitex-collector.ps1 so every pass, including -CheckOnly, asks the existing-process launcher to revalidate the live Clock Authority gate before it can mark the worker healthy. The launcher verifies the existing PID and refreshes only the attestation; it does not restart the worker. If the gate is blocked, the watchdog records CLOCK_AUTHORITY_BLOCKED. Backup: watch-nobitex-collector.ps1.bak-live-gate-refresh-20261220.
- PowerShell parser validation passed. A -CheckOnly run during the blocked state returned NOBITEX_COLLECTOR=CLOCK_AUTHORITY_BLOCKED;PID=8472; process count remained one.
- Windows Time Service was running and configured with the two existing NTP peers. w32tm /stripchart showed both peers at approximately -267 to -280 ms relative to the local clock.
- Issued one normal w32tm /resync /rediscover while the Collector was blocked. The command completed successfully, but subsequent stripchart samples remained around -273 ms and W32Time reported root dispersion about 8.06 seconds. No /force, registry change, peer replacement, or Clock Gate tolerance reduction was applied.
- Latest observed ingestion gate remains BLOCKED with CLOCK_OFFSET_OUT_OF_TOLERANCE and CLOCK_AUTHORITY_STABILITY_QUORUM_PENDING. Collector PID 8472 remains alive but ingestion is paused by the gate.
