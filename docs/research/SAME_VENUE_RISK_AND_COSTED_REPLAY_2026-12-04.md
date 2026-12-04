# Same-Venue Futures Risk Tiers and Costed Replay — 2026-12-04

## Dashboard risk-tier correction

The mobile dashboard previously fetched Bybit public risk tiers unconditionally, while the primary Mark Price path selected Bitget first. This mixed two exchanges' risk schedules and could produce a misleading liquidation estimate even when both endpoints were individually valid.

The `/api/risk-tiers` route now resolves the provider from the same cached `/api/snapshot` result that supplied Mark Price:

- Bitget Mark Price → Bitget USDT-Futures public position tiers.
- OKX Mark Price → OKX public linear position tiers.
- Bybit Mark Price → Bybit public linear risk tiers.
- Unknown provider or failed same-venue tier retrieval → unavailable; no cross-venue substitution.

The route includes both `provider` and `mark_price_provider` for auditability.

Bitget implementation uses the public `GET /api/v2/mix/market/query-position-lever` endpoint with `productType=USDT-FUTURES` and exact symbol. Parsed fields are tier, min/max notional, max leverage and `keepMarginRate`. The endpoint does not publish an MM deduction in its documented response. Atlas therefore sets the numeric deduction input to zero only as an explicit model assumption and marks `maintenance_margin_deduction_verified=false`; the UI warns that the estimate may be optimistic. This is not an exchange liquidation-price quote.

Live Android check on ZECUSDT:
- Market/Mark Price provider: Bitget crypto USDT Futures.
- Risk tier provider: Bitget USDT Futures.
- 10 public tiers returned.
- Tier 1: 0–20,000 USDT, MMR 1.00%, maximum leverage 75x.
- The API response is read-only. No account or order permission is used.

Official endpoint reference: Bitget Classic Contract Position API, Get Position Tier:
https://www.bitget.com/docs/catalog/classic-contract-position/classic-contract-position

## Costed execution replay

Added `atlas/backtesting/costed_execution.py` and `tests/test_costed_execution.py`.

The replay:
- loads exact-source OHLCV, authorized Futures L2, realized funding settlements and same-venue Mark Price from SQLite in read-only mode;
- rejects mixed venues, invalid/crossed books, duplicate or out-of-order timestamps, stale marks, and OHLCV gaps;
- requires both exchange and receive timestamps to be beyond decision latency before entry;
- fills buys at ask and sells at bid, applies explicit per-side fee and slippage assumptions, and caps top-of-book participation;
- charges funding only at observed settlement timestamps during the actual holding interval, using a fresh same-venue Mark Price;
- prevents entries/exits from using quotes outside the OOS window;
- fingerprints exact window data and configuration;
- never enables dispatch, paper ledger mutation, or live trading.

The current implementation is a fixed-rule rolling OOS replay; it does not fit parameters on the training slice. Training and test timestamps are recorded for later strategy-specific fitting. It must not be interpreted as a complete optimized walk-forward framework.

### Actual database checkpoint

Using `runtime/state/research_90d_clean.sqlite3`, Bitget source-separated data, 1m candles and the default 120/30/30 split:

| Symbol | 1m candles | Authorized L2 quotes | Mark rows | OOS windows | Closed trades |
|---|---:|---:|---:|---:|---:|
| BTCUSDT | 494 | 6,601 | 98 | 9 | 30 |
| ETHUSDT | 493 | 6,555 | 99 | 9 | 26 |
| SOLUSDT | 493 | 6,557 | 0 | 9 | 15 |
| XRPUSDT | 493 | 6,556 | 0 | 9 | 26 |
| DOGEUSDT | 494 | 6,484 | 0 | 9 | 22 |

All five reports remain `BLOCKED`. The reasons include fewer than 30 independent OOS windows, L2 quote coverage gaps, top-of-book entry/exit capacity failures, unresolved positions at window end, unverified fee tier, uncalibrated slippage and unverified funding coverage. SOL/XRP/DOGE have no Mark Price rows in the inspected archive, so funding settlements cannot be costed safely for those symbols when a position crosses a settlement time.

These trade counts are engineering smoke-test outputs only. They are not validated performance, profitability evidence, or Paper Edge Gate inputs.

## Safety state

- `DRY_RUN=True` and Paper/read-only scope preserved.
- No exchange order API or dispatcher was added.
- No bot was registered or capital allocated.
- No Git commit or push was performed.


## Post-backfill SOLUSDT costed replay checkpoint — 2026-12-04

Authenticated `/api/costed-walk-forward?symbol=SOLUSDT` returned HTTP 200 after the 168h candle backfill. Input counts: 10,082 Bitget 1m candles, 10,361 authorized Bitget L2 quotes, 277 Bitget realized funding records and 164 fresh same-venue Mark records. The result remains `BLOCKED` and `eligible_for_paper_edge_gate=false`; execution authorization remains false.

Blocking reasons returned: `FEE_TIER_NOT_VERIFIED`, `FUNDING_COVERAGE_NOT_VERIFIED`, `INSUFFICIENT_INDEPENDENT_OOS_WINDOWS`, `ONE_OR_MORE_OOS_WINDOWS_INVALID`, `OOS_WINDOWS_WITHOUT_TRADES`, `QUOTE_COVERAGE_GAP`, `SLIPPAGE_MODEL_NOT_CALIBRATED`, `UNRESOLVED_POSITION_AT_WINDOW_END`.

The BTCUSDT request exceeded the 90-second client timeout during this diagnostic; no BTC result is claimed from that request. This does not change the successful OHLCV coverage report. The SOL result demonstrates that completing candle history does not remove independent execution-cost and OOS gates.
