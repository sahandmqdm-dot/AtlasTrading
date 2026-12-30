# Atlas NiceGUI Operations & Market Intelligence Dashboard

## Run

From the AtlasTrading-Git directory:

```powershell
.\.venv\Scripts\python.exe .\atlas_nicegui_dashboard.py
```

The candidate service binds to `127.0.0.1:8502`. The existing Streamlit service on `127.0.0.1:8501` is retained as rollback until explicit acceptance.

## Data and safety boundaries

- Central market database is opened with SQLite `mode=ro` and `PRAGMA query_only=ON`.
- Decision history and signal journal are also opened read-only by the dashboard.
- No collector, risk, account, order, or Git mutation path exists in the dashboard.
- No full-file integrity scan or unbounded fact-table aggregation is performed on the multi-GB market database.
- Dashboard snapshot cache: 15 seconds.
- Quality cache: 900 seconds; it samples the latest 5,000 quality rows and latest 2,000 collection-error rows by integer primary key. Counts are explicitly sample-scoped, not lifetime totals.
- Market coverage queries are bounded to the trailing 168-hour window and use database-native resolution keys `1`, `5`, and `15`.

## Unified Market Intelligence view

- Reads the append-only `runtime/decision_history.sqlite3` adjudicator journal and displays the latest stored record for each symbol/timeframe pair (maximum 300 pairs).
- Preserves the persisted 15-agent roster, individual votes, score, eligibility, veto, reasons, and execution timing.
- Marks stale analyses and incomplete agent rosters; it does not recalculate decisions or fabricate a fresh signal.
- Displays persisted scalar market-context features separately from agent verdicts.
- New analysis runs now append their actual directional signal and LONG/SHORT futures scenario brackets to `adjudicator_engine_outputs`, linked to the exact adjudicator `history_id` and audit hashes. The extension journal is append-only and hash-chained; the dashboard checks the row hash, prior-hash link, run identity, and input/output hashes before displaying its outputs.
- Directional output (single Stop/TP where a direction exists) is distinct from the two-sided scenario plans (Entry, Stop, TP1, TP2, R:R). Scenario plans are explicitly non-authorizing and do not imply an order.
- Older history rows predate this extension and remain marked `NOT_PERSISTED`; the dashboard does not reconstruct missing brackets from votes or current candles.
- Reads the separate `runtime/state/signals.sqlite3` signal journal and its TP records. Entry, stop, and targets are shown only when actually persisted.
- APEX-Quant is read from its own append-only `runtime/apex.sqlite3` journal (latest 50 rows); the latest run's 15 specialist outputs are displayed separately. APEX's `EngineProposal` / CrossEngineContract supports a snapshot-aware adapter, but the current `Decision` journal record does not persist that shared snapshot identity.
- ChartAnalyzer is read from its own `agent_journal.db` predictions table (latest 100 rows). Raw forecast P(up), its calibration status/sample count, Q10/Q50/Q90, t-eff, market type, verdict, gate, and persisted plan are displayed. P(up) is not labeled calibrated when calibration is in warm-up; Q-quantiles are forecast quantiles, not TP1/TP2.
- ChartAnalyzer's standalone futures scenario module returns LONG/SHORT watch scenarios, but its output is not present in the current prediction journal rows. The dashboard reports this as not persisted rather than inventing brackets.
- Atlas, APEX, ChartAnalyzer, and the separate Signal Journal remain distinct evidence streams until a common `snapshot_id`, provider lineage, and availability cutoff are recorded and validated. No majority vote across unlinked engines is computed.
- An empty signal journal means no signal-journal records exist; it does not mean zero prices or authorize deriving a trade from agent votes.

## PIT semantics

- Structural coverage counts stored candles and is not PIT certification.
- Backfilled lineage is excluded from PIT-proven counts.
- The strict PIT count requires `LIVE_RESPONSE`, a positive receive timestamp, and lineage `first_observed_at_ms` no earlier than the completed candle close.
- This is intentionally conservative. If a bar was first observed before close, its final-value availability time cannot be inferred from that first-observation record; it is not counted as proven.
- The dashboard does not grant risk authorization. Clock Authority's local timestamping PASS is not equivalent to PIT certification.

## Operational panels

- Market-feed freshness by symbol and feed.
- 168-hour structural and strict PIT coverage by symbol/timeframe.
- Sampled quality issue incidence and latest per-symbol quality state.
- Android-to-Windows import batch evidence, including duplicates and conflicts.
- Collector watchdog attestation state.
- Clock Authority consensus, offset, uncertainty, source-group count, and policy flags.
- Persisted per-symbol/timeframe Atlas adjudicator decisions, specialist evidence, directional engine outputs, and LONG/SHORT scenario brackets.
- Separate APEX 15-agent decision journal and ChartAnalyzer forecast / trade-gate journal, with explicit cross-engine linkage status.

## Validation

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_atlas_nicegui_dashboard.py tests\test_engine_output_history.py tests\test_analysis_engine.py tests\test_external_engine_dashboard.py tests\test_unified_decision.py -q
```

The dashboard should remain on port 8502 until HTTP, database-read, UI, and concurrent collector acceptance checks pass. Do not remove the Streamlit fallback as part of this migration.


## Unified Decision Engine (fail-closed)

- The dashboard now builds a normalized, read-only evidence board across Atlas-15, APEX-15 and ChartAnalyzer.
- The pure engine lives in `atlas/analysis/unified_decision.py`; it does not call agents, fetch market data, or generate a new signal.
- Cross-engine fusion requires matching, known, non-empty symbol, timeframe, market type and horizon; a shared non-empty `snapshot_id`; verified lineage; explicit timezone-aware `available_at` and `expires_at`; fresh evidence; and at least two distinct engines.
- Missing snapshot, mismatched instruments/horizons, unverified lineage, missing availability/expiry, stale data, abstention, or direction conflict fails closed.
- Entry, Stop, TP1 and TP2 are copied only from a persisted, validated primary Atlas bracket. They are never inferred from specialist votes, forecast quantiles, or a NO_TRADE plan.
- The output always keeps `risk_authorized=false` and `execution_authorized=false`.
- A consolidated per-instrument decision table now exposes one row per source/symbol/timeframe/market-type/horizon group, including fusion state, source count, side, persisted Entry/Stop/TP1/TP2, derived R:R when available, bracket status, and the fail-closed reason.
- Repeated history from the same engine and exact scope is de-duplicated before fusion; repeated historical rows cannot count as extra engine votes.
- No aggregate confidence is manufactured; per-engine scores remain in their original engine panels.
- Current persisted Atlas/APEX/ChartAnalyzer evidence is not cross-engine comparable; the dashboard must show `INSUFFICIENT_DATA` / `UNLINKED` rather than manufacture a LONG/SHORT.
- Contract audit: `docs/UNIFIED_DECISION_CONTRACT_AUDIT.md`.
- Tests: `tests/test_unified_decision.py`.


## Explicit runtime paths and session secret

The dashboard never falls back to the retired `Atlas_Full_Project_Bundle_2026-12-07` or `Atlas-Ecosystem/modules` paths. Configure these environment variables for the intended host before launch:

- `ATLAS_MARKET_DB_PATH` (required): absolute path to the canonical central Atlas market SQLite database. If unset or missing, the market and Margin panels return `UNAVAILABLE`; no old database is selected.
- `ATLAS_COLLECTOR_STATUS_PATH` (optional): absolute path to the collector watchdog status JSON.
- `APEX_DECISION_DB_PATH` (optional): absolute path to the APEX decision journal.
- `CHARTANALYZER_JOURNAL_DB_PATH` (optional): absolute path to the ChartAnalyzer prediction journal.
- `ATLAS_CLOCK_DB_PATH`, `ATLAS_DECISION_DB_PATH`, `ATLAS_SIGNAL_DB_PATH` (optional): override local runtime journals; defaults remain inside this repository's `runtime` directory.
- `ATLAS_DASHBOARD_STORAGE_SECRET` (required at startup): randomly generated secret with at least 32 characters. The old hard-coded public constant has been removed.

Margin symbols are the six Nobitex IRT pairs `BTCIRT`, `ETHIRT`, `ZECIRT`, `SOLIRT`, `XRPIRT`, and `NEARIRT`. The separate four-symbol `SYMBOLS` constant is retained for the existing spot-history overview and is not the Margin universe. Missing per-symbol candles/catalog evidence still fails closed.
