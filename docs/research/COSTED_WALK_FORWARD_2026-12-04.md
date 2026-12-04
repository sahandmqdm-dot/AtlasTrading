# Trade-level costed Futures walk-forward replay — 2026-12-04

## Deliverable

- Engine: `atlas/backtesting/costed_execution.py`
- Unit tests: `tests/test_costed_execution.py`
- Dashboard API: `GET /api/costed-walk-forward?symbol=BTCUSDT`
- Dashboard panel: Treasury → Trade-Level Costed Walk-Forward · Research Only

The module is a read-only research simulator. It has no exchange client, order route, ledger write, bot registration, capital allocation, dispatcher or live-trading path.

## Data provenance and isolation

The Android SQLite loader uses exact, explicit source selections:
- OHLCV: `bitget`
- Futures L2: `bitget_linear_ws`
- Realized funding settlements: `bitget`
- Mark Price observations: `bitget`, `linear_perpetual`, `event_type=mark`, `quality_status=FRESH`

Every loaded quote, funding settlement and Mark Price is tagged with the selected symbol. Mixed venue/source/symbol inputs are rejected. L2 quotes require the Futures linear USDT perpetual scope, `execution_authorized=1`, contiguous sequence quality, a matching order-book row, valid bid/ask and positive displayed sizes.

The loader opens SQLite in read-only mode. `source_selection_explicit` means the exact source filters were applied; it is not cryptographic proof that a provider supplied authentic data.

## Execution model

- Strategy decision is made only after the candle close.
- Entry/exit waits for both exchange and receive timestamps to be beyond the configured decision latency.
- Long entries consume Ask; long exits consume Bid. Short entries consume Bid; short exits consume Ask.
- An additional 2 bps/side slippage assumption is applied beyond the quoted executable side.
- Fee assumption is 5 bps/side. Neither the actual account fee tier nor this slippage model is verified/calibrated.
- A fill is all-or-none and walks the authorized captured L2 ladder using a 10% per-level participation cap. The engine computes depth VWAP and rejects quantities that exceed captured depth; it never extrapolates unseen liquidity. An explicit extra slippage assumption remains on top of observed depth impact until calibrated from actual execution records.
- Stop/target exits are evaluated on timestamped executable quotes, not OHLC candle highs/lows.
- Funding is charged only at observed settlement timestamps, using the latest prior same-venue Mark Price, with a 180-second maximum mark age.
- A position that cannot be closed with a fresh executable quote inside its OOS window invalidates that window.
- Quote coverage gaps above 30 seconds invalidate a window; decision latency is 1 second and quote freshness limit is 5 seconds.

The walk-forward uses non-overlapping 30-candle OOS windows and a 120-candle historical warm-up. It uses fixed strategy/risk parameters; it does not fit or optimize parameters in the warm-up interval. The output must not be described as a fully optimized train/test walk-forward.

## Earlier Android database checkpoint (before depth-aware replay)

Latest direct run for BTCUSDT, 1m:
- 509 OHLCV candles
- 7,025 exact-source authorized L2 quotes
- 275 realized funding records in the archive
- 106 fresh same-venue Mark Price records
- 9 non-overlapping OOS windows
- 30 closed trades in the partial ledger
- Partial closed-trade gross PnL: approximately -6.3517 USDT
- Partial fees: approximately 3.0006 USDT; observed funding charged: 0 USDT
- Partial closed-trade net total: approximately -9.3523 USDT; partial profit factor approximately 0.2677

**The total is not a valid performance result.** The top-level `net_pnl` is deliberately null while the report is blocked. The partial figure includes only trades that closed; it excludes unresolved positions and cannot be used to infer expectancy or profitability.

Blocking reasons at this checkpoint:
- fewer than 30 independent OOS windows
- fee tier unverified
- slippage not calibrated
- funding coverage completeness not attested
- quote gaps above 30 seconds (largest observed fold gap approximately 380.58 seconds)
- top-of-book entry/exit capacity failures
- unresolved positions at OOS window boundaries

Funding records exist in the archive, but funding coverage is not attested as complete for every replay interval. The system does not treat an absence of observed settlements as proof of zero funding.

## Fail-closed policy

- `eligible_for_paper_edge_gate=false`
- `execution_authorized=false`
- `dispatch_enabled=false`
- `live_trading_enabled=false`
- Bot registry and paper capital allocation are unchanged.
- The report is not adapted into a `paper_edge_gate` candidate and cannot promote a strategy.
- The displayed fee/slippage settings are explicit assumptions, not verified venue facts.

## Validation

Focused suite: `tests/test_costed_execution.py`, `tests/test_cost_evidence_manifest.py`, `tests/test_mobile_server.py`, `tests/test_mobile_risk_js.py`.

The replay unit tests cover quote-side fills, spread/fee/slippage, realized funding with same-venue Mark Price, insufficient top-book size, mixed venue/symbol rejection, non-monotonic timestamps, SQLite read-only loading, and fail-closed eligibility. Latest focused validation run: 113 passed across the costed replay, cost evidence, data-quality, store, existing backtest/walk-forward, mobile-server and dashboard-JavaScript suites. Python compilation and git diff --check passed. The Android dashboard health and costed-replay API both returned HTTP 200 after restart.


## Depth-aware execution model update — 2026-12-04

The replay loader now joins authorized Futures L2 metadata to the normalized `order_book_levels` table and carries the captured bid/ask ladders into each executable quote. Replay requires both sides of full depth by default, checks that the ladder's first levels match the top-of-book projection, validates side ordering and positive finite price/quantity values, and rejects quotes without captured depth.

Fills now walk the relevant side of the book, apply the configured maximum participation independently to each level, and compute a depth VWAP. If captured levels cannot fill the requested quantity within the participation cap, the fill is rejected; the engine does not extrapolate into unseen liquidity. Each trade records entry and exit depth impact in basis points relative to the best quote. The explicit extra slippage assumption remains separate and must still be calibrated from real execution evidence. Full bid/ask ladders are included in each dataset fingerprint.

Real Bitget BTCUSDT checkpoint: 1,034 closed 1m candles, 9,539 authorized Futures L2 snapshots with 100 levels per snapshot (50 bid + 50 ask), 276 funding rows, and 242 fresh Mark Price observations. Depth-aware replay produced 26 OOS windows and 45 diagnostic closed trades; mean combined entry+exit depth impact was approximately 0.0599 bps per trade for the configured 100 USDT notional. Status remained `BLOCKED`: fewer than 30 windows, quote-coverage gaps, unresolved positions at window ends, unverified fee tier, uncalibrated extra slippage, and unverified funding coverage. These diagnostics are not a profitability estimate.

Focused tests: `tests/test_costed_execution.py`, `tests/test_cost_evidence_manifest.py`, and `tests/test_execution_data_quality.py` — 23 passed. Python compilation and `git diff --check` passed.


## Latest depth-aware Android checkpoint — 2026-12-04

The full-depth loader read BTCUSDT from the current database in read-only mode: 1,034 closed 1m candles, 9,539 authorized Futures L2 snapshots with 100 captured levels per snapshot (50 bid + 50 ask), 276 funding rows, and 242 fresh Bitget Mark Price observations. The depth-aware fixed-rule replay yielded 26 OOS windows and 45 diagnostic closed trades. Average combined entry+exit depth impact was approximately 0.0599 bps per trade at the configured 100 USDT notional. Status remained `BLOCKED` due to fewer than 30 independent windows, quote-coverage gaps, unresolved positions at window ends, unverified fee tier, uncalibrated extra slippage, and unverified funding coverage. The impact statistic is not a profitability result or a calibrated slippage estimate.

The L2 capture profile was reduced to 10 levels per side persisted every 5 seconds (sequence validation continues between persisted snapshots) to make a 168-hour forward evidence window practical on Android storage. The new profile must accumulate a fresh continuous interval; the earlier 50-level/500ms archive does not satisfy the new profile's forward-duration requirement by itself.

Latest combined validation: 69 passed, 1 deselected across costed replay, storage health, cost evidence, execution data quality, and mobile-server tests. Python compilation, generated dashboard JavaScript syntax, and `git diff --check` passed. The dashboard health endpoint returned HTTP 200 after restart.
