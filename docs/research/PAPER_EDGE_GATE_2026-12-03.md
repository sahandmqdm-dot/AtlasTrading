# Paper Entry Edge Gate — 2026-12-03

## Decision

Atlas remains paper-only. A Chief directional decision is not sufficient evidence to open a paper-fleet position. The Chief-to-fleet preview and dispatch now require a matching immutable `strategy_id` / `strategy_version` and a costed out-of-sample strategy-fleet report.

## Promotion requirements

- Exact strategy identity/version match between the Chief decision and research report.
- Research report explicitly remains `RESEARCH_ONLY`, `advisory_only=true`, and `execution_enabled=false`.
- At least 30 independent costed OOS evaluations with unique dataset fingerprints (provided by `rank_strategy_fleet`).
- At least three covered market regimes.
- Mean net expectancy strictly positive.
- Mean net profit factor strictly above 1.0.
- At least 60% positive costed OOS evaluations.
- Mean drawdown no greater than 10R.
- Existing Chief, Futures Mark Price, exchange tier, Kill Switch, fleet allocation, and central risk checks remain mandatory.

Missing strategy identity or missing edge report fails closed. The research ranker may still label a candidate after three evaluations for exploratory ordering, but the fleet-entry gate independently requires 30 unique costed OOS datasets; a research rank is not a capital-allocation approval. This gate does not authorize live execution and does not guarantee future profit.

## Current evidence — no strategy promoted

The 90-day realized-funding ICT / VWAP / RSI experiment was negative for all three variants. The chronological last-third 15-specialist replay recorded 1,740 trades and net PnL of -380.4147 under its modeled fees, slippage, and funding. All five symbols had profit factor below 1.0. Account-equity drawdown was explicitly invalid in that replay, and historical L2 execution costs were unavailable.

Consequently, no strategy has been registered as a ranked positive-edge candidate, and no Chief decision currently carries a strategy identity. The new gate intentionally blocks fleet dispatch until a genuinely positive, costed, regime-diverse OOS report exists.

## Forward data status

The cross-venue futures quality collector is recording Bybit and Bitget for BTC, ETH, SOL, XRP, and DOGE. The Bitget top-of-book collector has a large historical gap and currently insufficient density for spread OOS eligibility. New snapshots are forward-only; no historical spread is fabricated or backfilled.

## Safety

`DRY_RUN=True`; live order routes disabled; no exchange order client in the paper simulator; Kill Switch retained. No credentials are written to source, logs, or this report.

## Live journal diagnostics

The latest 15-minute forecast journal contained 2,729 pending and 29,146 resolved observations before the outcome-worker cycle; the worker subsequently examined 500, resolved 151, and left 349 waiting for their forecast horizon, with zero fetch errors. Across resolved one-bar directional forecasts, the scorecard had only two UTC-day blocks, so bootstrap inference remained `INSUFFICIENT_DAYS`. Example pooled diagnostics: market-regime accuracy 58.33% with mean forward return -0.239%; trend-analysis accuracy 57.14% with mean forward return -0.216%; price-action accuracy 54.51% with mean forward return -0.177%. These are directional forecast labels, not costed trade returns. No adaptive weights or strategy promotion were applied.

## Engineering verification

- Full repository test suite after the new gate: 1,180 passed.
- Python compile, inline JavaScript syntax, and `git diff --check`: passed.
- Android LAN health probe: online at `192.168.1.103:8765`; unauthenticated fleet API request returns HTTP 401.
- Existing forecast-capture and cross-venue quality collectors remain active; the outcome worker is active and resolving matured observations.
- No commit or push was made; pre-existing uncommitted work was preserved.


## Cost-evidence integrity hardening — 2026-12-04

The first version of the final gate trusted aggregate costs_included flags and headline metrics. That was insufficient to demonstrate that the underlying evaluation had complete, source-consistent cost evidence. The ranker and final paper-entry gate now require:

- A unique evaluation ID and a 64-character SHA-256 dataset fingerprint for every counted evaluation.
- One venue identity across market candles, realized funding settlements, and timestamped order-book spread evidence; cross-venue substitution is rejected.
- Realized exchange funding settlements with explicit coverage-complete metadata; estimated funding alone is not accepted.
- Timestamped half-spread evidence whose source coverage report is eligible; missing or stale snapshots cannot count.
- Explicit non-negative fee and slippage model parameters and named model identifiers.
- At the final gate, at least 30 unique evaluation IDs and 30 unique dataset fingerprints, with the candidate's aggregate count matching both lists.

Important limitation: these fields are auditable provenance assertions, not a cryptographic proof that a provider supplied the claimed observations. SHA-256 fingerprints establish byte identity only when the original dataset is retained and independently re-hashed. Fee and slippage values remain declared model inputs; half-spread is not a full market-impact or fill-quality model. Therefore this hardening closes the previous flag-only acceptance gap but does not make current data eligible automatically.

Existing legacy evaluations that only say costs_included=true are intentionally ignored by the ranker. No existing evaluation, strategy profile, or bot is promoted by this change.
