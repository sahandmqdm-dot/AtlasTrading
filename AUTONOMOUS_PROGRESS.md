# Autonomous Development Progress — Atlas Trading AI v6.0

## Active safety constraints
- Research and paper-only scope; `DRY_RUN=True` must remain enforced.
- `LIVE_TRADING_ENABLED=False`; no live order placement or Binance integration.
- Working directory has no Git metadata; edits are uncommitted and must not be described as committed.

## 2026-11-30 — Performance drift monitoring
- Added `atlas/analysis/performance_drift.py`: chronological per-agent baseline/recent rolling windows, ISO-8601 validation, Wilson confidence bounds, conservative alert gate (minimum absolute accuracy decline plus separated confidence bounds), and research-only result records.
- Integrated drift report into `AgentReplayReport` in `atlas/backtesting/agent_replay.py`; this is generated from replay observations and does not modify consensus or trade execution.
- Added `tests/test_performance_drift.py` for sustained drop, stable data, insufficient samples, agent sorting/input-order independence, and invalid timestamp/window.
- Focused validation: 17 drift/performance tests passed; after replay integration, 23 replay/drift/performance tests passed.
- Next: broad regression run; if clean, audit risk/paper lifecycle for stale marks, missing exchange funding assumptions, and fleet atomicity before any UI wiring.
- Broad regression: **687 passed in 42.35s** with five Streamlit-dependent modules excluded; `compileall` passed. No test failures.
- Follow-up hardening: normalize ISO timestamps to UTC before sorting, including mixed naive/aware timestamp inputs; focused drift/replay tests rerun.

## 2026-11-30 — Paper-ledger mark freshness hardening
- Added additive SQLite migration `mark_updated_at` to paper positions. Open and batch-open records initialize the mark timestamp; updates refresh it.
- `mark_to_market()` now validates the freshness horizon and optional reference time, and reports stale/missing/future marks (`stale_mark_count`, `marks_fresh`, `oldest_mark_age_seconds`) instead of implying all stored marks are current.
- Added regression coverage for fresh vs stale marks, missing marks, future timestamps, and invalid freshness thresholds.
- Focused validation: bot-ledger + paper-fleet tests **21 passed**.
- Broad regression after drift-monitor and mark-freshness changes: **690 passed in 39.76s**, with the same five Streamlit-dependent modules excluded; Python compileall passed.

## 2026-11-30 — Fleet risk gate strengthened
- `PaperFleetCoordinator` now blocks proposed paper allocations if any existing open position has stale, missing, malformed, or future mark timestamps (configurable max mark age, default 120 seconds); `now` must be timezone-aware.
- Existing portfolio gross exposure is revalued using current marks, not entry price. Existing stop-risk is derived from actual mark-to-stop distance; positions without stops conservatively count as 100% notional risk.
- Added coordinator tests for stale mark blocking, naive-clock rejection, and current mark / actual stop-risk valuation.
- Focused validation: **24 passed**. Broad regression: **693 passed in 51.03s**, compileall passed, with five Streamlit-dependent tests excluded.


## 2026-11-30 — Paper execution gap-stop realism
- Extended `PaperTradingEngine.monitor_position` with optional candle open evidence. When a LONG stop is crossed by a gap-down open, the simulator uses the adverse open/mark reference rather than the stop trigger; for SHORT gap-up, it uses the adverse higher reference. Slippage remains applied after the reference price.
- Candle-open evidence is accepted only when positive and inside the supplied high/low range; absent or invalid open evidence preserves the previous range-based stop/target behavior. Stop still wins when both stop and target touch in one candle.
- Added parametrized LONG/SHORT gap-through-stop regression tests.
- Focused validation: paper-monitor tests **5 passed**.
- Execution/ledger/risk regression: `test_trading_system.py`, `test_ledger.py`, `test_bot_ledger.py`, `test_paper_fleet_coordinator.py`, and `test_futures_risk.py`: **112 passed**; `compileall atlas` passed.
- No live order functionality introduced. No Git metadata present; changes remain local and uncommitted.
- Next: broaden regression, review candle evidence ingestion so `candle_open` is actually supplied by monitoring callers, then inspect funding/slippage attribution and journal integrity.


## 2026-11-30 - Paper execution gap-stop realism
- Added optional candle-open evidence to paper stop monitoring. LONG gap-down stop fills use the adverse lower open/mark reference; SHORT gap-up fills use the adverse higher reference. Slippage is applied after this reference.
- Candle-open data must be positive and within the supplied candle range. If open is absent or invalid, previous high/low-based behavior remains. Stop remains prioritized if stop and target touch in one candle.
- Added parametrized LONG/SHORT gap-through-stop regression tests and wired candle open from the paper dashboard monitor.
- Focused paper-monitor validation: 5 passed. Execution/ledger/risk regression (trading system, ledger, bot ledger, fleet coordinator, futures risk): 112 passed; compileall atlas passed.
- No live order path was added. Project has no Git metadata; edits are local/uncommitted.
- Next: broaden regression, review execution evidence and funding/slippage attribution, and test monitor freshness/integrity.


## 2026-11-30 — Funding event idempotency
- Added `bot_funding_events` registry keyed by exchange `funding_event_id` in `atlas/trading/bot_ledger.py`.
- `BotLedger.apply_funding(..., funding_event_id=...)` now applies each identified exchange funding event once across all open bots for that symbol; exact retries return 0 and do not duplicate position charges/events.
- Reusing an event ID with a different symbol/rate is rejected; transaction rollback preserves balances. Legacy calls without an event ID remain supported but are not retry-safe.
- Added regression coverage for multi-bot long/short funding retry and event-ID collision.
- Backups: `atlas/trading/bot_ledger.py.pre_funding_idempotency.bak`, `tests/test_bot_ledger.py.pre_funding_idempotency.bak`.
- Initial focused tests: 20 passed; broader regression and compileall executed after patch.
- Safety: paper ledger only; no exchange order path or live trading enabled.


## Funding settlement time eligibility fix (2026-11-30)
- Funding events now apply only to positions whose `opened_at` is at or before the settlement timestamp (UTC-normalized).
- Prevents charging positions opened after a historical funding settlement.
- Idempotency behavior retained; existing retry test now uses explicit pre-settlement position timestamps.
- Added regression test for pre/post-settlement positions.
- Validation: `pytest -q tests/test_bot_ledger.py` -> 21 passed; combined ledger/risk/paper suite -> 115 passed; `python -m compileall -q atlas` passed.
- No live order route or exchange execution introduced.


## SignalStore risk metrics upgrade (2026-11-30)
- Extended SignalStore.stats with total R, cumulative R max drawdown, per-trade Sharpe diagnostic (only when variance sample is sufficient), average MFE/MAE in R, and explicit gross-only limitations.
- Metrics remain research diagnostics; fees/slippage/funding/fill quality not modeled and no decision weights/execution authority are added.
- Added metric regression test.
- Validation: signal-store suite -> 9 passed; combined signal/ledger/risk/paper regression -> 124 passed; compileall passed.


## Performance Drift sample integrity guard (2026-11-30)
- Added per-agent duplicate normalized UTC evaluation timestamp rejection to avoid duplicate observations inflating sample counts/confidence bounds.
- Duplicate timestamps across different agents remain permitted.
- Added regression coverage for both behaviors.
- Validation: combined agent performance/drift, signal, ledger, paper fleet, futures risk regression -> 144 passed; compileall passed.
- Drift remains research-only; no execution or agent weighting controls are enabled.


## Regime classification safety priority (2026-11-30)
- Updated `classify_regime` priority so high-volatility / volatility-expansion labels override trend labels. Strong trend readings can remain present as secondary fields, but regime execution context is marked volatility expansion. Compression is next; trending labels only when volatility flags do not dominate.
- Regression test ensures strong directional indicators with HIGH volatility classify as VOLATILITY_EXPANSION.
- Validation: selected regime/drift/signal/ledger/paper/risk suite -> 159 passed; compileall passed.
- Advisory only; no routing/execution integration was enabled.


## Adaptive Strategy Router research module (2026-11-30)
- Added `atlas/analysis/adaptive_router.py`, a pure advisory regime-routing policy. Trend regime routes trend research only; range/unclear routes mean-reversion research only; compression is breakout-watch only (no prediction); volatility expansion/HIGH volatility blocks strategy routing and returns risk-filter-only; low confidence (<0.40) and unknown regime fail closed.
- Validates confidence and volatility inputs; no execution authority and not integrated into order paths.
- Added seven routing/validation test cases (parameterized invalid confidence cases included).
- Validation: combined suite -> 169 passed; compileall passed.

[2026-11-30] SignalStore ambiguity diagnostics fixed: stats now counts AMBIGUOUS separately while excluding ambiguous outcomes from expectancy, PF, drawdown, MFE/MAE, and resolved trade denominator. Added regression test; targeted suite passed (10 tests); compileall passed.

[2026-11-30] Added atlas.research.evidence_gate: fail-closed descriptive OOS net-R evidence check; requires adequate trade count, confirmed costs, positive expectancy, PF, drawdown cap and positive OOS windows. Research/paper-only. Tests added for gross-only insufficient evidence, passing thresholds, NaN and boolean input.
\n[2026-11-30] Added atlas/research/strategy_registry.py: immutable strategy version/config fingerprints, OOS/costed evaluation provenance, UTC-aware bounds, dataset SHA-256, duplicate dataset reuse protection per strategy-version, research-only evaluation records. Tests: 17 passed (registry + research pipeline); compileall passed. No live execution.
\n[2026-11-30] Added atlas/research/orchestrator.py: executes validate_oos, builds candle-level SHA256 manifest, extracts net-R trade/fold outcomes, runs Evidence Gate, records costed OOS provenance in StrategyRegistry, returns advisory-only report. Fixed JSON serialization of infinite PF to the string Infinity. Integration test verifies gate + registry wiring and execution disabled. 20 tests passed (orchestrator/registry/research); compileall passed. No live execution.
\n[2026-11-30] Added atlas/research/strategy_fleet.py research-only ranker for costed OOS strategy evidence, dataset uniqueness, minimum independent evaluations/regime coverage, positive expectancy/PF floors, consistency>=60%, drawdown cap; bounded heuristic score (not probability). Added tests/test_strategy_fleet.py. Discovered metric validation ordering bug during tests; fixed. Final suite: 26 passed across fleet/orchestrator/registry/research; compileall passed. Execution remains disabled.
\n[2026-11-30] Added atlas/research/portfolio_allocator.py: research-only weight allocator from ranked positive-score/positive-expectancy candidates, drawdown-tempered strength, configurable budget and per-strategy cap, leaves unused budget unallocated, excludes ineligible candidates. Explicit warning: correlations, portfolio DD, margin, liquidity, execution not optimized. Tests tests/test_portfolio_allocator.py; regression suite 30 passed; compileall passed. No live execution.

[2026-11-30] Added atlas/research/correlation_portfolio.py Correlation-Aware Portfolio diagnostics: strict UTC timestamp intersection (no zero-fill), pairwise correlation matrix/high-correlation flags, equal-weight vs inverse-volatility portfolio return/drawdown comparison, worst-period and stress-quantile returns, simultaneous portfolio-loss periods. Fail-closed validation for malformed timestamps, duplicate samples, non-finite returns, thresholds, and short samples; warnings explicitly avoid claiming diversification without sufficient evidence. Advisory-only/execution disabled. Tests: 4 new; focused research regression 34 passed; compileall passed.
[2026-11-30] Correlation module extended with `allocate_correlation_penalized_research_weights`: high-correlation-neighbor count penalizes candidate strength before capped budget allocation. Explicitly heuristic (not covariance optimizer), no trading instructions. Added test proving clustered candidates receive lower weight than an unclustered peer. Correlation/allocation focused tests: 9 passed; compileall passed. Full test collection attempted; 5 unrelated Streamlit UI collection errors due missing `starlette` in Termux Python 3.14 environment and Streamlit singleton collision after import failures; core focused suites remain passing.
[2026-11-30] Added Regime-Conditioned Portfolio Risk analysis: per-regime return/drawdown and empirical VaR/CVaR tail estimates, per-regime correlation matrices with sample floors, rolling correlation matrices, strict common timestamp alignment and validated normalized weights. Explicitly research-only with external regime labels and no margin/liquidity/slippage model. Tests include regime splits, rolling correlations, tail metrics, invalid weight handling and missing regime data. Focused combined suite 37 passed; compileall passed.
[2026-11-30] Added rolling-correlation warning diagnostics for high rolling correlation and abrupt shifts (absolute delta >=0.30), using descriptive thresholds. Test confirms both alert types; correlation/research combined regression 38 passed, compileall passed. These are research warnings, not automated trade controls.
[2026-11-30] Added `atlas/research/capital_protection.py` research-only capital threshold evaluator: NORMAL, REDUCE_RISK, STOP_RESEARCH_ALLOCATION; drawdown, daily loss, consecutive losses, scenario threshold, suggested budget heuristics; equity after scenarios. Added deterministic stress scenario builder for market shock, correlation breakdown, liquidity haircut, funding cost. Invalid values fail closed. No kill switch connection/live orders. Focused combined regression 39 passed; compileall passed.
[2026-11-30] Added weighted portfolio stress simulator applying explicit per-strategy shock losses, normalized weights, funding cost and liquidity haircut assumptions; reports contributions and stressed equity. Validation requires exact weight/shock key coverage and bounded values. Tests included. Combined research regression 46 passed; compileall passed.


## Atlas unified Research Risk Orchestrator (2026-11-30)
- Added `atlas/research/risk_orchestrator.py` to fuse Strategy Fleet, Capital Protection, Correlation and Stress reports into a fail-closed advisory verdict: RESEARCH_CLEAR, CAUTION, REDUCE_RESEARCH_RISK, STOP_RESEARCH_ALLOCATION, or INSUFFICIENT_DATA.
- `RESEARCH_CLEAR` requires complete correlation/stress reports, at least one ranked candidate, NORMAL capital protection and no warnings; missing reports cannot clear.
- Rejects upstream reports with execution enabled; output explicitly sets execution/live authorization false.
- Added eight tests covering clear, missing reports, capital stop/reduce, high correlation, stress threshold, no ranked candidate, and execution-enabled input.
- Validation: focused research suite 54 passed; `compileall atlas/research` passed. Advisory-only; no live orders or execution controls.

## Unified Risk panel integration and full test collection repair (2026-11-30)
- Added `atlas/ui/research_risk_panel.py` to render only actual session-provided fleet/protection/correlation/stress reports; absent upstream reports show waiting state without fabricating data.
- Integrated the panel into `app.py` after live research rendering.
- Added explicit `starlette>=1.0,<2` to requirements to repair the missing Termux Streamlit dependency encountered during pytest collection.
- UI focused regression after dependency repair: 20 passed; risk/UI regression after panel integration: 28 passed.
- Full suite after dependency repair and before panel integration: 771 passed in 68.89s.
- Panel integration compiles successfully; full suite rerun pending.
- Panel consumes session-state report keys but upstream fleet/protection report producers are not yet connected. This is intentionally a waiting/diagnostic panel, not live portfolio risk output.


## 2026-11-30 — Paper Ledger Risk Visibility and Orchestrator Warning Hygiene
- Added : strictly read-only SQLite snapshot of actual paper ledger closed/open trade counts, realized PnL, fees, wins and win rate. Missing database/table reports UNAVAILABLE; it does not invent starting equity, drawdown or daily loss.
- Integrated the snapshot into the unified research risk UI as informational metrics; clearly labels realized metrics and avoids treating them as equity or drawdown.
- Orchestrator now treats  as informational rather than a caution-triggering warning; sample-size and other warnings remain actionable.
- Added snapshot tests; focused snapshot/orchestrator tests: 10 passed.
- Full suite: **773 passed in 44.90s**, exit code 0. Compileall passed for changed modules.
- No live execution, account access, exchange orders, or operational kill-switch integration introduced.

Progress log correction details:
- The paper ledger snapshot module is atlas/research/paper_ledger_snapshot.py and uses a read-only SQLite connection.
- Correlation message 'No high-correlation pairs detected' is now informational, not an alert.

## 2026-11-30 — Paper Ledger Risk Analytics v2
- Expanded the read-only paper-ledger snapshot to derive closed-trade cumulative realized PnL curve, realized-peak drawdown (absolute), UTC daily PnL, worst realized day, current and maximum consecutive losses.
- Percentage drawdown is deliberately withheld without explicit valid starting equity; when provided, it is labeled realized-equity-only and excludes open-position mark-to-market. Input validates finite positive capital.
- UI now shows absolute realized drawdown, worst realized day, loss streaks and a closed-trade curve table, with explicit scope warnings.
- Focused tests (snapshot + ledger): 29 passed; UI/orchestrator focused tests: 11 passed.
- Full suite: **774 passed in 43.92s**, exit code 0; `compileall atlas app.py` passed.
- Paper analytics are observational only; no operational capital protection or exchange integration.

## 2026-11-30 — Paper Risk UI Starting Capital Reference
- Added optional user-entered starting capital reference (default zero/unset) to paper-risk panel. When set, snapshot computes realized-only equity drawdown percentage and daily realized PnL as percentage of the reference; displays daily metrics. It does not alter trade sizing or account balances.
- Added assertions for daily realized percentage signs. Focused tests: 3 passed; UI/paper/risk tests: 18 passed. Full suite: 774 passed in 38.46s; compileall passed.

## 2026-11-30 — Paper Mark-to-Market Equity Engine
- Added `atlas/research/paper_equity.py`, a read-only calculator for paper ledger equity using explicit starting capital and caller-supplied timestamped mark snapshots.
- Includes realized net PnL, directional open-position gross PnL, estimated round-trip fees, net unrealized PnL, estimated equity, return, and gross exposure.
- Missing, stale, future-dated, or invalid marks fail closed; no network calls or exchange account access.
- Integrated optional display in research risk panel using `atlas_paper_mark_snapshots` session-state input; the mark producer is NOT yet connected, so live MTM may remain unavailable until a trusted mark-data producer populates it.
- Added three unit tests. Focused equity/ledger/risk tests: 14 passed. Full suite: **777 passed in 39.55s**, exit code 0; `compileall` passed.
- Assumptions/limitations explicitly shown: supplied fee-rate estimate, funding/slippage/liquidation/external cash flows excluded, paper-only, no execution authority.

## 2026-11-30 — Paper Mark Price Collector v1
- Added `atlas/research/paper_mark_collector.py`: concurrent collection by symbol with ordered per-symbol provider failover; accepts only explicit exchange `mark_price` fields, never last/close/index fallbacks.
- Validates requested symbol (including OKX `-USDT-SWAP` alias), provider provenance, finite positive price, timezone-aware timestamp, freshness and future timestamps. Returns AVAILABLE/PARTIAL/UNAVAILABLE diagnostics and always marks execution disabled.
- Added six collector tests covering primary preference, provider failover, stale/wrong symbol rejection, OKX instrument alias, partial coverage/deduplication and invalid limits/clock.
- Validation: collector + paper-equity + Bitget/OKX/Bybit adapter suites **71 passed**; full project suite **783 passed in 55.68s**, exit code 0; `compileall -q atlas app.py` passed.
- This is a tested collection service, not yet wired to the dashboard or automatically invoked. No exchange order API, private account endpoint, or live execution was introduced.

## 2026-11-30 — Paper Equity Dashboard Integration
- Integrated the previously isolated mark collector with the Paper Trading panel using an explicit user-entered starting-equity reference. The per-trade `fixed_quote_notional` is never treated as account capital.
- Added a manual `REFRESH PAPER EQUITY` action. It enumerates all open paper-ledger symbols, fetches public mark prices through the currently configured OKX provider, validates provenance/symbol/timestamp/freshness via the collector, and computes read-only mark-to-market equity.
- Equity display includes estimated equity, realized net PnL, estimated unrealized net PnL, gross exposure, position marks, and scope limitations. Missing/stale/mismatched marks fail closed; no stale Last Price substitution.
- Added `database_path` metadata to PaperLedger solely to support the existing read-only equity calculator opening the ledger in SQLite read-only mode.
- Fixed symbol normalization for OKX `BTC-USDT-SWAP` aliases: remove the `SWAP` suffix after punctuation normalization, preserving the `BTCUSDT` base symbol.
- App now supplies the configured cached OKX public mark fetcher to the panel. This integration is currently OKX-only; multi-provider dashboard failover is not claimed.
- Validation: focused suites **42 passed**; full project suite **783 passed in 71.35s**; `compileall -q atlas app.py` passed. Ruff is not installed in the Termux environment, so lint validation remains outstanding.
- Workspace is an extracted directory without a Git repository; no commit could be created. No live order path, exchange credentials, wallet endpoint, or live execution was added.


## 2026-12-01 — Multi-Exchange Mark Failover and Portfolio Risk Diagnostics
- Wired Paper Equity dashboard mark collection to ordered public Mark Price providers: Bitget → configured OKX → Bybit Linear. Each symbol failovers independently on endpoint error or validation failure; no Last/Close/Index fallback.
- Panel now accepts a provider list, preserving the previous callback path for tests/compatibility. The dashboard path is configured with the provider list.
- Extended PortfolioRiskReport with Long/Short gross notionals, largest-position symbol/share, and diagnostic risk level (NORMAL/WARNING/CRITICAL). WARNING is informational at 80% of gross/net limit or 75% symbol concentration; CRITICAL reflects existing veto reasons. These diagnostics do not replace the entry veto logic.
- Added two tests for directional exposure and concentration/near-limit warning. Focused portfolio/paper UI tests: 23 passed; compileall passed. Collector/equity/panel tests: 16 passed.
- Full suite started; final result pending at log update.
- No live order capability, credentials, wallet access, or exchange private endpoints added.

- Validation correction/final: two newly added portfolio tests initially failed because their fixtures triggered the existing fail-closed correlation evidence and net exposure veto. Fixtures were corrected to provide valid correlation data and independent directional limit; implementation was unchanged. `tests/test_portfolio_risk.py`: **14 passed**. Full suite after corrections: **785 passed in 38.81s**, exit code 0.

## 2026-12-01 — Horizon-separated Agent Scorecard API
- Extended `PredictionJournal.agent_scorecard()` to expose resolved directional agent diagnostics through the existing scorecard, with optional symbol/timeframe/horizon filters.
- Crucially, aggregates are grouped by forecast horizon rather than pooling horizons (avoids treating overlapping forecasts as independent); only resolved directional LONG/SHORT observations are scored. HOLD/neutral outcomes excluded.
- Ranking eligibility remains minimum-sample gated (default 100); scorecard remains advisory, not strategy PnL or execution permission.
- Added regression coverage for horizon separation, sample gating, filters and invalid input.
- Validation: prediction-journal + scorecard tests **18 passed**; compileall passed. Full suite rerun pending.
- No live orders, exchange private APIs, or execution authority added.

## 2026-12-01 — Consensus Evidence Family Audit hardening
- Updated `audit_consensus()` to classify known specialist roles into stable evidence families instead of relying solely on vague reason text.
- Added fail-closed handling for malformed scores/fields and duplicate agent identities; malformed input yields no consensus supporters rather than crashing or inflating consensus.
- Updated methodology text to clearly state this is a role/text heuristic, **not statistical correlation or true independence**.
- Regression tests cover generic report text with role mapping, overlap counting, duplicate identities, and non-finite score rejection.
- Validation: targeted consensus/final-adjudicator tests **15 passed**; full suite **789 passed in 39.50s**.
- Initial test expectation was corrected to account for rounded score output; implementation retained.
- Integrated the consensus fragility heuristic into the Agent Replay dashboard: flags fewer than 3 directional specialists, low family diversity (<50%), and high family overlap (<50% heuristic independence). UI labels this as heuristic only and avoids presenting a clear state as a profitability guarantee. `app.py` compileall and targeted tests **5 passed**.

## 2026-12-01 — Shared Paper Equity Snapshot in Risk Dashboard
- Removed the duplicate/placeholder mark-input path from the research-risk panel.
- Research Risk now consumes the exact `atlas_paper_equity_report` produced by the Paper Trading panel, verifies the same starting-capital reference, and displays the same equity, unrealized PnL, exposure, mark status and provider list.
- This avoids a second fetch cycle and divergent snapshots. No new market fetch is triggered by Research Risk.
- Focused tests: 14 passed; full suite: **789 passed in 40.48s**; compileall passed.
- A prior patch attempt briefly introduced a syntax error in the panel; it was corrected immediately, compiled successfully, and then the full test suite passed.

## 2026-12-01 — Regime Adaptive Intelligence diagnostics
- Added `atlas/analysis/regime_adaptive_intelligence.py` with canonical regime labels (TREND, RANGE, HIGH_VOLATILITY, BREAKOUT, TRANSITION), alias normalization, fail-safe unknown-label mapping to TRANSITION, and per-agent regime-split OOS performance diagnostics.
- Reuses the existing performance summary logic for accuracy, Wilson lower bound, balanced accuracy, shrinkage, and sample eligibility. Duplicate same-agent evaluation timestamps are rejected.
- No agent weights are applied; module is explicitly research-only. This is a performance evaluator, not yet a new OHLCV regime classifier.
- Focused validation: 16 passed. Full regression: 793 passed in 40.11s. `python -m compileall -q atlas app.py` passed (exit 0).
\n## Regime Transition Tracker (2026-12-01)\n- Added `atlas/analysis/regime_transition_tracker.py`: stateful hysteresis, candidate regime confirmation, minimum confidence, duplicate/out-of-order timestamp rejection, and candidate reset after data gaps.\n- Added `tests/test_regime_transition_tracker.py`: 6 focused tests passed.\n- Full regression after change: **803 passed in 44.27s**; `compileall -q atlas app.py` passed (exit 0).\n- Research-only: no signal weighting or execution integration. Caller must feed one report per closed candle.\n\n## Regime Stability Monitor (2026-12-01)\n- Added `atlas/analysis/regime_stability.py`: rolling-window dominant regime share, transition count/rate, mean confidence, conservative heuristic stability score, and STABLE/MIXED/UNSTABLE/INSUFFICIENT_DATA status.\n- Added `tests/test_regime_stability.py`: 5 tests. Combined focused tracker+stability tests: **11 passed**.\n- Full regression: **808 passed in 39.58s**; compileall passed (exit 0).\n- Stability score is heuristic and descriptive, not calibrated; both modules remain advisory and not wired into execution.\n\n## Regime Intelligence Pipeline (2026-12-01)\n- Added `atlas/analysis/regime_intelligence.py`: combines causal OHLCV classifier, stateful transition tracker, bounded regime stability observations, warnings for duplicate/out-of-order timestamps; stateless report helper included. No exchange fetch/UI/execution integration.\n- Added `tests/test_regime_intelligence.py` (4 tests). Focused tests: 4 passed.\n- Full regression: **812 passed in 45.20s**; compileall passed.\n- Stability window resets after configured timestamp gap; reports are advisory only.\n\n## Agent Regime Reliability Matrix (2026-12-01)\n- Added `atlas/analysis/agent_regime_reliability.py`: per-agent/regime classification into INSUFFICIENT_SAMPLE, LOW_CONFIDENCE, DIRECTION_COVERAGE_MISSING, DIRECTION_BIASED, RESEARCH_RELIABLE; thresholds configurable.\n- Added `tests/test_agent_regime_reliability.py`: 4 tests passed.\n- Full regression: **816 passed in 40.74s**; compileall passed.\n- No automatic weight changes; relies on existing OOS observation records and Wilson LCB/balanced accuracy.\n\n## Regime Conflict Scoring (2026-12-01)\n- Added `atlas/analysis/regime_conflict.py`: heuristic timeframe regime/direction disagreement, transition timeframe detection, weighted higher timeframe bias, score/status.\n- Added `tests/test_regime_conflict.py`: 5 tests passed.\n- Full regression: **821 passed in 41.58s**; compileall passed.\n- Score is heuristic (not calibrated probability) and does not authorize entries; sparse timeframe coverage is warned.\n\n## Regime Intelligence UI Integration (2026-12-01)\n- Added `atlas/ui/regime_intelligence_panel.py`: read-only panel for stored regime intelligence, conflict, and reliability reports; no market fetch and no synthetic reports.\n- Integrated panel import and render call into `app.py` after research risk panel.\n- Added `tests/test_regime_intelligence_panel.py`: 2 tests. UI integration-focused tests: **11 passed**.\n- Full regression: **823 passed in 40.38s**; compileall passed. Panel remains WAITING_FOR_REPORTS until producer reports are populated in session state.\n\n## Closed-Candle Regime Producer Integration (2026-12-01)\n- Integrated session-state producer into `app.py` using existing OKX futures scan candles and stored timeframe. Filters candles by open timestamp + timeframe duration <= UTC now (closed candles only), rejects duplicates/malformed data, requires >=60 closed bars. No extra exchange fetch.\n- Pipeline persists in Streamlit session state and advances only with unique closed-candle timestamps; timeframe change creates fresh state.\n- Panel helper tests: **6 passed**. Full regression: **827 passed in 39.75s**; compileall passed.\n- Panel now receives live-scan-derived regime reports; multi-timeframe conflict and reliability sections remain unavailable until their report producers are wired.\n\n## Regime Research Quality Gate (2026-12-01)\n- Added `atlas/analysis/regime_research_gate.py`: RESEARCH_CLEAR/CAUTION/INSUFFICIENT_DATA based on closed-bar count, transition, candidate, confidence and stability. This is a research gate only, never live execution authorization.\n- Integrated gate into `RegimeIntelligenceReport` and displayed it in Streamlit regime panel.\n- Gate tests: 4 passed. Full regression: **831 passed in 40.19s**; compileall passed.\n
## 2026-12-01 — Android Baseline and Prediction Resolver Leakage Guard
- Created a verified compressed source backup at `~/AtlasTradingAI-backups/atlas-android-20261201-035204.tar.gz` (871 KB); excluded `.env`, runtime state, caches and bytecode.
- Initialized local Git branch `android-baseline`; baseline commit `cc98894` tracks 321 project files. `.env` and runtime state remain ignored.
- Audited `PredictionJournal.resolve()`: previous selection admitted a candle whose open time preceded prediction issuance whenever its close was later, allowing pre-prediction price movement into the forecast outcome.
- Resolver now starts from the first timeframe boundary at/after prediction timestamp, excludes in-progress candles, requires the expected first future candle to be present, and retains closed-candle/horizon checks.
- Added regression coverage for missing first future candle; updated timestamp fixtures to valid timeframe boundaries.
- Focused validation: prediction journal, journal bridge and scorecard **22 passed**; module compile passed.
- Research-only. No execution route, exchange private endpoint, or live-order capability changed; `core/exchange.py` DRY_RUN remains true.

## 2026-12-01 — Read-only Prediction Outcome Scheduler Core
- Added bounded `PredictionJournal.pending()` retrieval with validated filters and deterministic ordering.
- Added `atlas/ai/outcome_scheduler.py`: resolves eligible pending observations from caller-supplied OHLCV batches keyed by symbol/timeframe; missing batches and incomplete horizons remain pending; a malformed/gapped market is isolated and reported without stopping other markets.
- Scheduler is deterministic and idempotent through the journal's conditional status update; it does not fetch exchange data, infer missing candles, or access execution.
- Added tests for successful resolution/idempotent rerun, missing market data, incomplete candle horizon, per-market gap isolation, and validation.
- Focused validation: **26 passed**.
- Integration boundary is intentional: no production provider poller or app timer is wired yet. The next step is a freshness/closed-candle adapter and explicit lifecycle integration, after auditing the provider construction path.

## 2026-12-01 — Provider-backed Outcome Evaluation Adapter
- Added `atlas/ai/outcome_service.py` to fetch pending markets from injected public futures providers with per-market failover (Bitget → OKX → Bybit), symbol normalization (including OKX `BASE-USDT-SWAP`), source/timeframe checks, timezone/alignment checks, OHLC validation, duplicate rejection, and independent closed-candle filtering.
- Added a lazy public provider factory; construction makes no network requests and uses no private credentials.
- Provider fetches are bounded to 1,000 bars; horizons above 995 bars are explicitly reported rather than silently under-fetched. Provider failures are isolated per market and reported.
- Focused validation: **31 passed** across outcome service, scheduler, journal and market-data router tests.
- Important integration boundary: no unattended polling, dashboard action, or prediction producer is connected yet. The pilot bridge currently has no production call site; this service is callable infrastructure pending a safe authenticated/manual trigger and end-to-end prediction source.
