# Futures cost-evidence coverage manifest — 2026-12-04

## Scope

The new `atlas.research.cost_evidence_manifest` module (schema v3) builds a read-only, source-explicit coverage/provenance report from the research SQLite database. The `/api/cost-evidence` dashboard endpoint exposes the same report. It does not create strategy evaluations, calculate realized trade PnL, write to the ledger, register bots, allocate capital, dispatch agents, or authorize live execution.

## Source identity

The dashboard audit explicitly selects:
- Venue assertion: `bitget`
- OHLCV source: `bitget`
- Realized funding source: `bitget`
- Futures L2 source: `bitget_linear_ws`
- Market scope: `FUTURES_LINEAR_USDT_PERPETUAL`

These source identifiers remain separate in the report. The venue label is an explicit caller assertion, not a cryptographic proof of provider identity. Other venues, legacy `bitget`, REST `bitget_linear`, and `ramzinex_spot` rows are not substituted for the selected WebSocket L2 stream.

## Validation

Per symbol the manifest:
- Reads only L2 metadata with `execution_authorized=1` and the exact Futures market scope.
- Requires `SEQUENCE_CONTIGUOUS` metadata and a matching timestamped top-of-book row.
- Rejects missing, invalid, crossed/locked, non-positive, or clock-skewed quotes.
- Measures the latest uninterrupted segment duration, expected observation density, p95/max gap, duplicates, and latest observation age. A segment restarts after any exchange-timestamp gap above the configured 30-second ceiling.
- Retains full-archive duration, snapshot count, maximum gap, and historical break count separately; old outages remain auditable but do not permanently invalidate a later clean segment. The manifest fingerprint includes the full archive records and diagnostics.
- Checks exact-source OHLCV in the observed L2 window and records candle gaps/alignment.
- Reports realized funding settlements from the exact selected source. Funding is charged in a future replay only when a position interval overlaps an actual settlement timestamp.
- Hashes the selected source records and manifest policy with deterministic SHA-256.

Default coverage policy is 168 hours, 2.5-second expected L2 interval, at least 80% density, maximum 30-second gap, and 120-second freshness. Thresholds are not weakened to make current data pass.

## Live database checkpoint

The audit on the Android database `runtime/state/research_90d_clean.sqlite3` returned:
- BTCUSDT: 5,783 authorized contiguous snapshots; 3.9576 hours; density 100%; max gap 689.082 seconds.
- ETHUSDT: 5,741 snapshots; 3.9581 hours; density 100%; max gap 689.070 seconds.
- SOLUSDT: 5,749 snapshots; 3.9582 hours; density 100%; max gap 689.079 seconds.
- XRPUSDT: 5,750 snapshots; 3.9582 hours; density 100%; max gap 689.083 seconds.
- DOGEUSDT: 5,697 snapshots; 3.9586 hours; density 99.73%; max gap 688.913 seconds.

All five symbols are blocked by insufficient 168-hour forward duration and a collection gap above the 30-second ceiling. Fee tier is not verified and slippage is not calibrated, so none can be declared costed OOS-ready. Funding history contains 275 realized settlements per symbol in the selected Bitget source, but zero settlements fall inside the current L2 capture window (latest archived settlement: 2026-12-03 16:00 UTC, while the capture starts later). A replay must charge funding only when a position interval overlaps an actual settlement timestamp; the historical archive alone does not establish funding coverage for an arbitrary later holding interval, nor does it establish spread or fill coverage.

## Safety and limitations

- `eligible_for_costed_oos=false`, `edge_gate_compatible=false`, `execution_authorized=false`, `dispatch_enabled=false`, and `live_trading_enabled=false`.
- Top-of-book spread is not an executable fill model and does not model market impact.
- Fee tier and slippage require separate venue-specific verification/calibration.
- A SHA-256 fingerprint proves deterministic byte/content identity for the selected records, not that the exchange supplied authentic data.
- The report is coverage/provenance only. It must not be submitted to `paper_edge_gate` as a completed OOS evaluation.

## Tests

Focused validation:
- `tests/test_cost_evidence_manifest.py`
- `tests/test_execution_data_quality.py`
- `tests/test_ohlcv_store.py`
- `tests/test_mobile_server.py`

Latest focused run after final fingerprint refinement: 83 passed. Python compilation and git diff --check passed.

## Continuity audit refinement — 2026-12-04

The first live audit treated the maximum gap anywhere in the entire archive as a permanent gate failure. That made a past collector outage continue to block a later uninterrupted capture even after the feed recovered. Schema v2 now separates the latest uninterrupted segment (the only segment eligible for the minimum-duration/density checks) from full-archive diagnostics. No observations are interpolated or deleted, and the historical maximum gap/break count remains available to the dashboard. The dashboard now displays `continuous snapshots / archive snapshots`; its Hours, Density, and Max gap columns refer to the latest uninterrupted segment.

After the collector scope was expanded to include the replay universe (BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, DOGEUSDT), the first v2 API checkpoint reported approximately 2.09 hours in the latest uninterrupted segment for each symbol, with segment maximum gaps between 16.0 and 21.6 seconds. The full archive remained approximately 4.69 hours long and retained 14 historical breaks per symbol, including an archive maximum gap of approximately 689 seconds. All symbols remain blocked because the uninterrupted segment is far shorter than 168 hours and fee/slippage evidence is still incomplete. This is a more accurate gate, not a relaxation of the 168-hour threshold.

Focused tests after the continuity change: `tests/test_cost_evidence_manifest.py` and `tests/test_mobile_server.py` — 52 passed. Final combined validation (`test_cost_evidence_manifest`, `test_costed_execution`, `test_execution_data_quality`, `test_mobile_server`, `test_mobile_risk_js`) — 74 passed; JavaScript syntax check, Python compilation, and `git diff --check` passed. Python compilation and `git diff --check` passed.

## Collector scope update — 2026-12-04

The quality collector now polls the existing 11-symbol universe plus SOLUSDT, XRPUSDT, and DOGEUSDT, so the five-symbol costed replay universe receives same-provider Mark Price observations. It runs every 180 seconds; the first expanded cycles completed in approximately 84–108 seconds. The five-symbol WebSocket L2 collector remains active. A later database checkpoint showed approximately 7,000 authorized WebSocket snapshots per symbol across the archive and ongoing receive timestamps. The funding-history worker is also active on its hourly schedule; no synthetic settlement was inserted. The latest stored realized Bitget funding settlement at the checkpoint remained 16:00 UTC, so the next settlement must be observed from the exchange before it can be used in a replay.

The Android dashboard was restarted using the repository start/stop scripts and its LAN health probe returned HTTP 200 at `192.168.1.103:8765`. Health continues to report `dry_run=true`, `live_trading_enabled=false`, and `order_execution_routes=false`.


## Android storage safety — 2026-12-04

A device storage audit found only approximately 9 MB free while `research_90d_clean.sqlite3` occupied approximately 2.1 GB and the normalized L2 table contained 6,290,670 level rows. A read-only filesystem check showed the app-data volume at 100% utilization. Active research writers were paused; a passive WAL checkpoint showed all 868 pending frames checkpointed, then a truncate checkpoint returned `(0, 0, 0)` and reduced the 72 MB WAL to zero bytes without deleting database rows. Approximately 79–84 MB became available. The Android dashboard process was left running. No database rows, research reports, or user files were deleted.

Added `atlas.operations.storage_health.storage_health`, an authenticated `/api/storage-health` endpoint, and a System dashboard storage card. Storage status is `CRITICAL` below 512 MB free, `WARNING` below 2 GB, otherwise `HEALTHY`; the API reports database/WAL footprint and denies research-write permission while critical. The five long-running data collectors (Bitget replay bars, Funding history, Futures quality, Bitget Futures L2 WebSocket, and Ramzinex shadow) now fail closed before starting a new write cycle when storage is not healthy. Focused storage tests: 2 passed.


### Storage recovery and controlled capture restart

The approximately 9 MB free-space checkpoint occurred while a broad depth-aggregation query was still running and creating a large SQLite temporary file. After that query exited, the temporary file was released and available storage returned to approximately 4.4–4.7 GB (filesystem use approximately 90.36%). The persistent 2.18 GB research database and its data were retained. This distinction matters: the device was under severe transient pressure, but the persistent database itself was not consuming the additional temporary space.

The L2 capture was restarted at 10 levels per side and a 5,000 ms persistence interval (sequence validation still processes the live stream between persisted snapshots). This materially lowers archive growth compared with 50 levels persisted every 500 ms. The 1m and 15m Bitget candle collectors, 14-symbol quality collector, hourly source-separated Funding collector, and Ramzinex shadow collector were also restarted after storage returned to HEALTHY. Bybit Funding requests continued to return HTTP 403; Bitget records were received, while Bybit errors remain explicit and are not replaced with Bitget data.

`/api/storage-health` is now refreshed every 30 seconds while the dashboard is visible. At the latest checkpoint, it reported HEALTHY, approximately 4.76 GB free, database approximately 2.18 GB, and WAL approximately 4.2 MB.


### Final operational checkpoint — 2026-12-04

Storage monitor now reports HEALTHY with approximately 4.75 GB available (90.37% filesystem used), approximately 2.18 GB research DB, and approximately 4.25 MB WAL. The dashboard health probe returned HTTP 200 on `192.168.1.103:8765`; storage diagnostics are refreshed every 30 seconds while the dashboard is visible. The five-symbol L2 collector, 14-symbol quality collector, 1m and 15m replay-bar collectors, hourly funding collector, and Ramzinex shadow collector are running under the reduced-storage profile. A recent indexed metadata checkpoint showed 59 authorized L2 snapshots per replay symbol in the inspected recent interval and fresh Bitget Mark Price rows for all five symbols. Bybit Mark Price rows were stale at that checkpoint; they remain venue-separated and are not substituted for Bitget. Bitget Funding history was current through 00:00 UTC; Bybit Funding remained stale at 16:00 UTC the prior day because its public API returned HTTP 403. No zero funding is inferred from missing settlements.

Final targeted test batch: 69 passed, 1 deselected. The full project test suite was not run. No commit or push was performed.


## Schema v3 — bounded-cost audit and source-specific mark validation

The v3 implementation supersedes earlier checkpoint values and default settings above:

- The L2 coverage scan is bounded to `minimum_l2_duration + 2 hours` before the current time. `archive_*` diagnostics therefore describe the scanned lookback, not the complete historical database. This avoids an unbounded full-history join against the multi-million-row depth table.
- Coverage cadence default now matches the reduced Android collector profile: 5-second persisted snapshots, 10 levels per side, maximum 30-second gap, and 120-second L2 freshness.
- Full-depth shape is validated at deterministic one-minute samples plus the latest snapshot. The dashboard explicitly reports valid samples / sampled snapshots; this is **not** a claim that every stored ladder was exhaustively re-read. Each simulated trade still validates and walks its exact depth book.
- The manifest now requires same-venue Mark Price observations (`futures_market_observations`, exact provider, `linear_perpetual`, `mark`, `FRESH`, positive `mark_price`, valid exchange/receive timestamp relationship), checks density against a 180-second expected interval, and rejects stale latest marks. It refuses a Mark Price provider different from the selected venue.
- Realized Funding coverage is measured within the current L2 capture window against the configured 8-hour settlement cadence. No settlement is fabricated when the window contains none.
- The cost-evidence endpoint now checks 1m OHLCV to align with the trade-level costed replay, rather than expecting a newly closed 15m candle to exist inside a short new L2 window.
- Manifest schema is `atlas-cost-evidence-coverage-v3`; all execution, dispatch, and live-trading flags remain false.

### Latest live v3 audit

The five-symbol read-only audit completed in approximately 13 seconds and returned `BLOCKED` with a deterministic manifest fingerprint. Each symbol had approximately 0.45–0.51 hours of latest contiguous L2, approximately 98.2–98.6% observation density, and all one-minute depth samples (including the latest snapshot) passed the 10-level-per-side shape check. Each symbol had 29–30 matching 1m OHLCV candles. No realized Funding settlement fell inside the newly started L2 capture window, so funding window coverage is 0% and remains a blocker.

Latest same-venue Mark Price results varied: BTC and DOGE were fresh; ETH and SOL had stale latest marks (approximately 172s and 132s); XRP was fresh at approximately 114s. The 120-second stale threshold therefore blocks ETH and SOL. Fee tier remains unverified and slippage remains uncalibrated for every symbol. No symbol is costed-OOS eligible and no profitability claim is made.

Focused v3 tests: `tests/test_cost_evidence_manifest.py` — 9 passed. The broader selected mobile-server validation before the Mark Price addition was 51 passed, 1 deselected; rerun the combined focused suite after the final UI changes. No commit or push was performed.


### Authenticated dashboard API verification — 2026-12-04

After restarting the Android dashboard to load schema v3, the LAN health probe returned `online` at `192.168.1.103:8765`, with `dry_run=true`, `live_trading_enabled=false`, and `order_execution_routes=false`. Authenticated `/api/storage-health` returned HEALTHY with approximately 4.35 GB free and research writes allowed. Authenticated `/api/cost-evidence` returned HTTP 200 and `BLOCKED` under schema v3 in approximately 10 seconds.

At this API checkpoint all five symbols had approximately 0.58 hours of latest contiguous L2, 388/388 deterministic depth samples valid, and fresh same-venue Mark Price (latest ages approximately 18–86 seconds). The report also found no realized Funding settlement in the new L2 window (0% window coverage), while the minimum 168-hour L2 duration remains unmet. Fee tier and slippage calibration remain blockers. This API checkpoint supersedes the earlier Mark Price staleness observation in the preceding v3 audit paragraph; it does not change the overall BLOCKED decision.


## L2 depth-impact characterization — 2026-12-04

Added `atlas/research/slippage_calibration.py` and `/api/depth-impact` plus a bilingual Treasury dashboard card. Despite the module's historical filename, this component intentionally reports **visible-book depth impact**, not realized slippage calibration. It is read-only and has no path to execution or ledger mutation.

Method:

- Source-isolated Bitget linear Futures L2 only (`bitget_linear_ws`), exact Futures market scope, execution-authorized snapshots, contiguous sequence, exchange age <=10s and receive delay <=5s.
- Deterministic one-minute sampling across a bounded 24-hour lookback, capped at 2,000 candidate samples per symbol; the latest valid snapshot is also included.
- Requires 10 positive, ordered levels per side and validates level-0 price/quantity against the stored top-of-book projection.
- Simulates buy/sell VWAP for 100, 250, 500, 1,000 and 2,500 USDT notionals with a 10% per-level participation cap. Reports p50/p90/p95 impact versus mid, fill rates and unfilled sizes. It never extrapolates beyond captured depth.
- The 10% participation cap is an explicit heuristic, not a calibrated market-impact law. Spread is included in impact; fees, funding, latency, queue position, adverse selection and subsequent market movement are excluded.
- The report explicitly returns `realized_slippage_calibrated=false` because the current research database has no actual exchange execution-fill ledger/table. It cannot be used to replace the extra slippage assumption in costed replay.

Latest live read-only sample (five symbols):

| Symbol | Valid samples | Span / density | $500 buy/sell P95 (bps) | $2,500 buy/sell fill rate |
|---|---:|---:|---:|---:|
| BTC | 406 | 14.57h / 46.4% | 0.2275 / 0.2064 | 98.0% / 97.8% |
| ETH | 405 | 14.57h / 46.3% | 0.3758 / 0.4271 | 95.1% / 95.3% |
| SOL | 406 | 14.57h / 46.4% | 1.8344 / 1.7819 | 38.9% / 34.7% |
| XRP | 406 | 14.57h / 46.4% | 1.6553 / 1.3963 | 100% / 100% |
| DOGE | 405 | 14.57h / 46.3% | 2.7186 / 3.2665 | 100% / 100% |

These are sampled visible-book model outputs, not execution results, and are not directly comparable across different spread/volatility states without conditioning. The low SOL fill rate at 2,500 USDT is an important capacity warning under the current 10% per-level cap. The 100-USDT BTC and ETH p95 estimates are very small because the immediate top levels are deep in this sample; this does not imply low realized slippage after latency.

Focused tests: `tests/test_slippage_calibration.py` — 5 passed. The endpoint and dashboard are read-only; `execution_authorized`, `dispatch_enabled`, `live_trading_enabled` remain false.


### Final endpoint verification

The authenticated `/api/depth-impact` endpoint returned HTTP 200 after dashboard restart; the dashboard root also returned HTTP 200 and contained the new L2 Depth Impact card. Health remained online with `DRY_RUN=true`, `live_trading_enabled=false`, `order_execution_routes=false`; storage health was HEALTHY with about 3.8–3.9 GB free. All six collectors plus the mobile dashboard were active at the final process audit. Focused combined validation after UI integration: 75 passed, 1 deselected; Python compile, generated inline JavaScript syntax check and `git diff --check` all exited successfully.

The API's final sampled snapshot counts (about 401–402 per symbol) span about 14.57 hours in the 24-hour query window, but only about 46.4% of expected one-minute buckets are represented. This is sparse temporal coverage and must not be interpreted as a continuous 14.5-hour executable quote stream. The dashboard now displays sample span and density next to accepted/candidate sample counts. The module fingerprints the raw sampled metadata, top-of-book and depth ladders; repeated calls over a changing market naturally produce different fingerprints. The report remains `CHARACTERIZATION_ONLY`, never a slippage calibration.


Latest repeated API sample after the final dashboard restart: BTC/SOL/XRP 406 accepted samples; ETH/DOGE 405. The report is still `CHARACTERIZATION_ONLY`; the live endpoint returned HTTP 200, storage was HEALTHY with about 3.76 GB free, and the health endpoint confirmed DRY_RUN true, live trading false and order routes false. Seven relevant processes were active in the final process-count check (five collectors, dashboard and its auxiliary worker). The current density figure is more important than the raw sample count: approximately 46% of expected one-minute buckets over 14.57 hours, so continuous L2 evidence remains inadequate.
