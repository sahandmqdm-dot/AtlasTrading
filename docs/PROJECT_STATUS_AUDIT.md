# Atlas Trading AI v6.0 — Evidence-Based Repository Audit

**Audit date:** 2026-11-28  
**Repository:** C:\AtlasTrading-Git  
**Branch / HEAD:** main / 720a6afaea5f889a4dd2babd3df7137f4b9bdbf1  
**Working tree:** intentionally dirty before and after this audit; all pre-existing changes preserved. No reset, stash, commit, or push performed.

## Executive assessment

The repository contains a substantial research and paper-trading foundation, but it is **not yet an independently validated, production-grade Futures paper-trading platform**. The most important gaps are live data pipeline coherence, raw event ingestion/replay, realistic order-book execution simulation, margin/liquidation modeling through the backtest lifecycle, strict holdout/purged validation, confidence calibration, and durable operational recovery.

A green unit-test suite is evidence for tested behaviors only. It is not evidence that the entire requested operational chain is complete.

## Evidence matrix

| Capability | Status | Evidence present | Remaining risk / required work |
|---|---|---|---|
| Repository / runtime | Partial | Python 3.12.10; project venv; 393 tests collected before this audit; branch and dirty tree recorded | Dependency manifest is incomplete relative to installed runtime; pyproject.toml currently holds tool configuration, not a complete build/dependency contract |
| Exchange exclusions / execution safety | Partial (strong controls verified) | No Binance source/test/app integration found; core/exchange.py has no client and rejects place_order; safety tests cover live denial; .env: DRY_RUN=true, LIVE_TRADING_ENABLED=false | Full security review of every UI and execution call path remains necessary; do not infer impossibility from a single guard |
| OKX Futures REST | Partial | Live read-only probe: 532 USDT perpetual symbols; 60 BTCUSDT 15m candles returned; derivatives metrics, mark/last/index, and 99 risk tiers returned | At probe time latest candle was 2026-11-27T21:30:00Z, while probe time was 22:00:01Z; the candle was too old for the app's strict 15m freshness gate. Endpoint success does not make the snapshot tradable |
| Bybit Futures REST | Partial / externally blocked | Linear adapter and unit tests exist | Live health probe returned HTTP 403; no bypass attempted |
| Nobitex | Partial | Real spot adapter and scanner exist; spot-only capability explicitly declared | Not a Futures provider; cannot satisfy Futures snapshot or execution requirements |
| Market-data event stream | Missing | REST OHLCV, mark, funding/OI, order-book-derived metrics in OKX adapter | No verified tick-by-tick/trade stream, WebSocket sequencing/recovery, raw event archive, or deterministic market-event replay found |
| Unified Futures snapshot | Partial | FuturesSnapshot, FuturesRiskTier, FuturesSnapshotGate; Bybit assembler exists | Bybit assembler deliberately has no exchange risk tiers; OKX primary app scan still fetches separate endpoints directly and does not pass a unified assembled snapshot through this gate |
| Data Quality Gate | Partial | evaluate_data_quality, candle validation, age/continuity checks in analysis path, snapshot validation, regression tests | Primary app path needs one mandatory snapshot gate covering all required derivatives fields and their individual timestamps/provenance; no sequence-integrity gate without stream data |
| 15 specialists | Partial | 15 distinct deterministic classes in atlas/agents/specialists.py; unit tests for individual behaviors; replay/performance modules exist | Specialists share the same upstream market context and many shared features; no demonstrated independent model training or calibrated probabilities. Distinct classes do not establish statistical independence |
| Consensus | Partial | Veto-first weighted orchestrator; quorum/margin checks; evidence-family audit module | Static weights are not empirically calibrated; family grouping and double-counting audit are not yet a complete causal/independence model |
| Final adjudicator | Partial | Separate deterministic adjudicator; family and context confirmation; malformed/duplicate/veto tests | Confidence is a heuristic score, not probability calibration; decision output uses HOLD semantics in several inconclusive cases rather than fully normalized requested decision taxonomy |
| Futures Risk Engine | Partial | Exchange-sourced OKX tiers, mark price, liquidation-distance assessment, position sizing, portfolio-risk checks | Main scan still uses fixed small notional assumptions; no full account-independent portfolio margin/liquidation simulation across all positions, tiers, cross/isolated margin, funding and gap risk |
| Paper ledger | Partial | SQLite WAL ledger, transactional open/close/reversal, event table, attribution, persistent kill switch | Uses floating-point storage; lifecycle does not yet represent a full exchange-like order state machine or durable raw market-event journal |
| Paper execution | Partial | Simulated entry/exit, slippage/fees, stop/target monitoring, reversal, kill-switch checks | No verified limit queue priority, partial fills, cancel/replace, rejection/timeout state machine, depth-aware fills or full funding/margin/liquidation lifecycle |
| Backtesting | Partial | Chronological walk-forward, fees, slippage, funding settlements, equity curve, Monte Carlo, parameter stability and stress scenarios | No demonstrated purged CV/embargo or sealed holdout protocol; no full margin/liquidation model; some accounting/metrics use floats; no complete Sortino/Calmar/tail-risk/calibration report |
| Persistence / replay | Partial | SQLite paper ledger, decision history, attribution and agent replay modules | No complete event-sourced market state, idempotent ingestion keys, raw data retention policy, or end-to-end crash/restart replay proof |
| Operations / observability | Partial | Windows doctor/start/status/stop scripts; Streamlit health endpoint; logs; dashboard AppTest is being checked | No comprehensive structured metrics/tracing/alerting, long-duration soak test, or complete recovery verification |
| Documentation | Partial | README, SECURITY, CONTRIBUTING, progress log; this audit matrix added | Existing docs must be reconciled against actual configuration and runtime behavior |

## Provider configuration reconciliation

At initial audit, the local .env and .env.example both declared mock for spot and Futures providers, while the dashboard directly instantiated OKX. This mismatch has now been corrected narrowly:

- Local .env: MARKET_DATA_PROVIDER=nobitex_spot; FUTURES_MARKET_DATA_PROVIDER=okx.
- .env.example defaults now match those actual adapters.
- Settings validates supported provider identifiers.
- The dashboard's OKX cache/provider paths now call _configured_okx_provider(), which refuses to silently substitute OKX when the configured Futures provider is not okx.

Only the two provider selector values were changed in .env; secret values and safety flags were not changed. Bybit remains a separately exposed adapter/panel and is not accepted as the primary scan provider until a complete validated snapshot path exists.

## Newly corrected issue in this audit

A failed scan previously removed only atlas_last_scan while leaving other snapshot-derived objects in Streamlit session state, including mark data, Futures risk report, position risk, candles, OI/funding context and tier timestamp. Downstream paper UI could therefore still see artifacts from a prior successful scan.

Added atlas/ui/live_scan_state.py with clear_live_scan_state(), called on scan failure. It removes snapshot-dependent approvals and observations while preserving the paper ledger, Kill Switch, user controls and unrelated session state. Added regression tests for cleanup and idempotency.

## Current verification

- Test suite before this audit's new tests: 393 passed.
- After stale-state cleanup and its two regression tests: 395 passed.
- Ruff: passed after import sorting.
- Python compileall: passed.
- Live read-only probe: OKX symbols/candles/metrics/mark/risk tiers succeeded; Bybit returned HTTP 403.
- Dashboard health: HTTP 200 / ok.
- Safety config: dry-run true, live trading false; persistent paper Kill Switch remains tripped (Manual emergency stop from dashboard).
- No orders, no credentials, no Binance integration, no commit/push.

## Priority sequence

1. Reconcile provider configuration with the actual OKX scan path and make the selected Futures provider explicit.
2. Add an OKX unified snapshot assembler and require it in the dashboard analysis path; reject stale/incoherent metrics before specialist evaluation.
3. Persist raw REST/WebSocket market events with source/event/receive/process timestamps, deduplication, gap detection and deterministic replay.
4. Make specialist evidence lineage explicit; quantify shared feature families and calibrate confidence from chronological out-of-sample observations.
5. Complete the independent portfolio risk model, including exchange tier/margin/liquidation constraints.
6. Expand paper execution into an order/position state machine with conservative depth-aware fills, partial fills, fees, funding and liquidation.
7. Add sealed holdout governance, purged/embargo validation where appropriate, and full risk-adjusted performance reporting.
8. Verify restart/recovery, concurrency, long-run behavior, and security invariants end to end.

**Acceptance status:** NOT COMPLETE. No item above should be promoted to Complete without new implementation evidence and a relevant passing test or operational proof.

## 2026-11-28 — Display timezone and rial sizing update

The dashboard now renders user-facing timestamps in Asia/Tehran (IRST, UTC+03:30). This is a presentation-layer conversion only: canonical market timestamps, age checks, funding alignment, backtest chronology, persistence, and exchange payloads remain UTC-aware. Iran has no seasonal clock change under the current 2026 timezone rules. Tests cover the offset and naive timestamp rejection.

A read-only ZEC sizing panel accepts a toman budget and uses the direct Nobitex ZECIRT best ask (native RLS) to estimate gross ZEC quantity. RLS values are displayed as rial; toman display is rial divided by ten. The ZECUSDT × USDTIRT cross is informational only and cannot replace the direct pair's executable quote. The estimator excludes fees, deeper-book slippage, lot-size precision, and partial fills, so it is not an order instruction.

Validation for this update: 409 tests passed; Ruff and compileall clean; local dashboard health returned ok. Streamlit AppTest was attempted but did not complete within the remote execution window, so it is not claimed as passing. Live public Nobitex ticker reads were successful for ZECIRT, USDTIRT, and ZECUSDT at the time of the probe. No orders or authenticated endpoints were used.

## 2026-11-28 — ACI implementation status

Atlas Chief Intelligence is implemented as a deterministic final research layer and integrated into the live research panel and 3D Neural Scene. It requires exact 15-agent roster integrity, no specialist veto, weighted consensus + independent adjudicator + directional engine + READY strategy agreement, data quality PASS, matching fresh mark and risk report, fresh exchange risk tiers, allowed Futures risk status, matching strategy/signal price brackets and consistent fixed-notional sizing. Net reward/risk is checked after fee/slippage assumptions, with a minimum 1.5:1. Recommendations are BUY/LONG, SELL/SHORT, HOLD, or NO_TRADE. Evidence strength is explicitly heuristic, not calibrated probability. ACI expires after one scan timeframe.

Paper entry now additionally requires a matching, unexpired ACI PAPER_CANDIDATE with identical symbol/timeframe/entry/SL/TP, and independently rechecks mark and risk-tier freshness. ACI does not authorize exchange execution. DRY_RUN remains true, live trading disabled, persistent Kill Switch remains tripped. No order was placed.

Status: **Implemented / locally tested, live-market acceptance incomplete**. Full test suite: 422 passed; Ruff and compileall clean; synthetic Streamlit AppTest returned zero exceptions and rendered the ACI panel. These synthetic UI tests do not validate the strategy on live market data. No walk-forward/OOS calibration or long-duration paper-trading edge evidence is claimed. The fixed paper sizing remains 100 quote units at 1x and does not use wallet equity. Current external data-provider access and coherent snapshot availability remain separate blockers to live validation.

ACI follow-up validation: the synthetic positive branch rendered BUY / PAPER_CANDIDATE with bracket metrics and zero Streamlit exceptions; the persistent Kill Switch remained TRIPPED and the UI exposed no paper-open action. A narrow-stop case was correctly rejected at 1.07:1 net R/R after assumed fees/slippage versus the 1.50:1 floor. Final full suite after risk-tier provenance regression: 423 passed; Ruff, compileall and git diff --check clean; dashboard health ok. All AppTest market data here was synthetic and does not establish a live market edge.
