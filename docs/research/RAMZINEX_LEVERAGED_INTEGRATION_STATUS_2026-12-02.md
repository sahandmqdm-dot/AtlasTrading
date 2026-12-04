# Ramzinex Leveraged Trading Integration — 2026-12-02

## Executive result

The five workstreams now have a read-only implementation and testable research scaffold. **They are not equivalent to a production-ready Ramzinex leveraged connector.** The exchange's leveraged account/position API contract was not independently verified, and no authenticated account credentials or official position payload were available. Atlas therefore refuses to invent debt, collateral, maintenance margin, commitment-ratio or liquidation formulas.

## 1. Read-only market capability discovery — implemented and live-probed

- Verified public endpoint: GET https://publicapi.ramzinex.com/exchange/api/v1.0/exchange/pairs (HTTP 200).
- Verified public endpoint: GET https://publicapi.ramzinex.com/exchange/api/v1.0/exchange/orderbooks/{pair_id}/buys_sells (HTTP 200; live BTC/IRR sample returned 50 bid and 50 ask levels).
- atlas/market_data/ramzinex.py now parses pair metadata and bounded order-book depth, validates numeric levels and rejects empty/crossed books.
- No verified public historical OHLCV endpoint was established; no candle capability is advertised.

## 2. Leveraged account / position contract — fail-closed interface implemented; exchange integration blocked

- atlas/execution/ramzinex_margin.py defines a typed leveraged-position contract requiring exchange-reported position ID, side, leverage, collateral, debt, mark price, liquidation price, commitment ratio and timezone-aware exchange timestamp.
- It computes only distance to the exchange-reported liquidation price and freshness. It does not derive Ramzinex liquidation price or claim to reproduce the exchange's maintenance rules.
- Missing fields or stale/future snapshots fail closed. Warning thresholds (5% and 2% distance) are Atlas alert policy, not Ramzinex rules.
- Still required from Ramzinex: official leveraged API/Postman collection or documented endpoint contract and a sanitized sample payload. Public spot pairs/orderbook endpoints do not supply this.

## 3. Leveraged risk engine — safe calculation boundary implemented

- Risk states: NORMAL, WARNING, CRITICAL, LIQUIDATION_BREACH.
- Long/short distance logic is direction-aware.
- Exchange commitment ratio is retained as a reported metric; no assumed universal threshold is applied.
- No cross-margin or isolated-margin assumptions are made.

## 4. Paper / shadow execution — implemented

- atlas/research/ramzinex_shadow.py estimates VWAP from visible order-book depth, partial quantity, fee estimate and slippage estimate.
- Output explicitly states SHADOW_ONLY and execution_sent=false.
- It does not simulate queue priority, hidden liquidity, latency, market impact beyond displayed levels, or real partial-fill mechanics.
- Basis comparison rejects mismatched quote currencies rather than silently converting IRR/IRT and USDT.

## 5. Forward cross-exchange collection — collector implemented; evidence period not yet complete

- scripts/android/ramzinex_shadow_collector.py captures bounded Ramzinex order-book snapshots and attempts Bitget mark-price comparison for same-quote USDT pairs.
- Default interval 60 seconds, depth 10, retention 7 days; daily JSONL files are pruned by retention.
- A live forward sample is required before any transferability conclusion. The collector does not backfill historical Ramzinex order books.
- IRR-quoted pairs are never compared directly with USDT marks; an independently timestamped FX conversion layer is required first.

## Safety

- No authenticated account calls, order placement, cancellation, wallet transfer or withdrawals were performed.
- No API keys or secrets were requested or stored.
- core/exchange.py must remain DRY_RUN = True and LIVE_TRADING_ENABLED = False.

## Acceptance criteria before production

1. Official Ramzinex leveraged API specification and sanitized response for open/closed positions, leverage, collateral, debt, commitment ratio, mark/reference price and liquidation price.
2. Clarify isolated/cross behavior, fee/interest schedule, expiry/rollover, forced-close rules, price source and maintenance thresholds.
3. Reconcile Atlas risk output against the exchange UI for multiple long/short positions and leverage levels.
4. Capture at least 7 days of synchronized local order-book and global market data; validate clock drift, missingness and quote-currency basis.
5. Run time-separated shadow replay with fees, borrow/renewal costs, spread, depth, latency and conservative fill assumptions. Require positive OOS net expectancy and robust drawdown before considering any live workflow.

## Important product distinction

Ramzinex leveraged positions must not be treated as exchange-standard USDT perpetual futures by assumption. Generic spot order endpoints or an unofficial third-party integration do not establish the leveraged position API or its liquidation semantics.


## Live smoke-check addendum (2026-12-02 16:19 UTC)
- The bounded collector is running on Android at 60-second intervals, depth 10, seven-day retention. PID observed: 23779.
- 18 valid JSONL records were parsed successfully across the initial cycles; latest cycle returned all five requested symbols as locally readable.
- In the latest sample, all five local-vs-Bitget basis comparisons were marked BLOCKED_WIDE_SPREAD by the conservative 1% local spread gate. This is a market-quality finding, not a bug to bypass: the collector must continue to record, but Atlas must not transfer a global signal into a local entry while this gate blocks.
- Full repository test suite: 1063 passed in 76.33s. Compileall, focused tests (11 passed), and git diff --check passed.


## Live connector correction and restart (2026-12-02 17:37 UTC)

- A live REST inspection exposed an ordering assumption in the order-book parser: the exchange can return sell levels in reverse order. Sorting only the first `depth` rows still discarded the best asks.
- Corrected `fetch_order_book` to parse the complete returned side, sort bids descending and asks ascending, and only then cap to requested depth. This prevents false top-of-book spreads and incorrect shadow VWAPs.
- Added regression coverage for unsorted bid/ask arrays. Focused Ramzinex tests: 12 passed. Full repository suite: 1083 passed; `git diff --check` clean.
- Re-ran live public REST smoke check for BTC/USDT, ETH/USDT, SOL/USDT, XRP/USDT and DOGE/USDT. All five order books parsed; observed spreads were approximately 0.16%–0.51% in that sample. Cross-market results are `COMPARABLE`, not trade signals.
- Restarted the continuous read-only collector with the corrected parser: PID is recorded in `runtime/state/ramzinex_shadow/collector.pid`; interval 60 seconds, depth 10, retention 7 days. Latest log cycles report 5/5 symbols OK.
- This confirms public spot market-data connectivity only. It does not establish authenticated leveraged-position access or enable orders.

## 8. Follow-up API authentication investigation — 2026-12-02 17:55 UTC

- The official `ramzinex/php-sdk` repository (owned by the `ramzinex` GitHub organization) documents use of an authentication token and shows the private-request headers `Authorization2: Bearer <token>` and `x-api-key: <api_key>`. It links to the official Postman API documentation. This establishes a documented token/header pattern, but does **not** by itself verify the API-key/secret token-issuance flow, the current private endpoint schemas, or any leveraged-position endpoint.
- The official Postman documentation URL linked by that SDK could not be inspected through the current documentation reader. A separate community MCP implementation describes a `getToken` flow and private spot-account endpoints, but it is third-party evidence and is not accepted as sufficient proof for Atlas production integration.
- Therefore no guessed private endpoint, token exchange, or leveraged-position parser was enabled. Next verification must use the official Postman collection or an exchange-provided sanitized response. API credentials must never be pasted into chat.
- Android runtime check: `runtime/secrets/exchange-vault.json.enc` and `exchange-vault-meta.json` were absent at this check. Thus Atlas has not yet demonstrated that a Ramzinex credential was saved into its local encrypted vault; an API key created in the exchange panel is not the same as a key saved in Atlas.
- Public shadow collector was alive (PID 19033) and had recorded 483 snapshots: BTC 97, ETH 97, SOL 97, DOGE 96, XRP 96. Latest observed cycle at 17:51:08 UTC reported all five symbols OK. These are public order-book observations only, not account/position data.
- Focused Ramzinex regression tests: 12 passed. Safety invariants rechecked: `core/exchange.py` retains `DRY_RUN = True` and `LIVE_TRADING_ENABLED = False`.


## 2026-12-03 update — spot wallet connection

Atlas now verifies the locally stored Ramzinex API key/secret pair using the `getToken` flow and
reads the authenticated `summaryDesktop` wallet endpoint. The mobile Treasury displays native
per-currency total, available and in-order balances, with public currency metadata. A live probe
confirmed authentication and one non-zero currency row on the connected account; balances are
intentionally not copied into logs or diagnostic output.

This does **not** close the leveraged/Futures integration gap. Ramzinex spot wallet summary does not
provide verified Futures equity, margin, unrealized P&L, liquidation data or leveraged positions.
Atlas keeps those fields explicitly unavailable and labels Treasury reconciliation PARTIAL.
No order, cancel, transfer, withdrawal or address-generation endpoint is called.
