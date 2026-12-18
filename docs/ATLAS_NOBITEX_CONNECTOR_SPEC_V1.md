# ATLAS Nobitex Adapter Engineering Specification v1
Date: 2026-12-13
Status: DESIGN BASELINE — read-only implementation scope
Reference implementation: D:\\cripto\\bot_futures
Target: F:\\TradingProjects\\AtlasTrading-Git

## 1. Executive decision

Atlas already contains `atlas.market_data.nobitex.NobitexMarketDataProvider`. It is a public, read-only SPOT provider. Do not replace it with the reference project's mixed market/account/execution class.

Adopt the useful patterns from D:\\cripto:
- a provider/exchange interface boundary;
- a dedicated HTTP transport;
- explicit Ed25519 request signing for private endpoints;
- separate public market-data and private account adapters;
- fail-closed behavior;
- bounded retry only for safe read requests;
- a paper adapter isolated from exchange transport;
- endpoint-level probe tooling and auditable results.

Do not copy its unsafe or incomplete behaviors:
- float-based money/quantity models;
- missing wallet interpreted as zero balance;
- placeholder position fields and guessed leverage;
- inferred liquidation/fee formulas;
- unverified order payload/exitOrders assumptions;
- unfinished close_position implementation;
- treating successful read probes as proof of order execution.

## 2. Evidence from reference project

Inspected:
- exchange/nobitex.py
- exchange/base.py
- exchange/paper.py
- tools/check_nobitex.py
- risk/manager.py
- risk/market_info.py
- config.json
- nobitex_probe.json
- HANDOFF.md
- requirements.txt

Observed in the reference implementation:
- NobitexHTTP builds signature message as timestamp + HTTP method + path/query + exact serialized body.
- Ed25519 private key loader accepts PEM or base64/base64url 32-byte seed / 64-byte seed+public material.
- Auth headers are Nobitex-Key, Nobitex-Timestamp, Nobitex-Signature.
- Retry is limited to HTTP 429 GET requests; POST requests are not automatically replayed.
- Public candle probe requests BTCUSDT 1h with countback=1000.
- Private read probes cover margin wallets, active positions and BTCUSDT delegation limits.
- Probe output showed successful public candles/options/margin markets and authenticated wallet/positions/delegation-limit calls.
- The recorded probe showed empty wallet and positions arrays; this is not proof of funded/active account state.
- The reference module itself explicitly labels several assumptions unverified and close_position is NotImplementedError.

Important evidence caveat:
A successful authenticated GET/POST read request proves only that the endpoint accepted the request and returned a response. It does not validate order placement, cancellation, fill state, stop execution, liquidation behavior or production readiness.

## 3. Current Atlas baseline

Current file: `atlas/market_data/nobitex.py`
Current tests: `tests/test_nobitex_market_data.py`, `tests/test_nobitex_scanner.py`

Current Atlas provider characteristics:
- Read-only public SPOT data only.
- No credentials, private account methods, margin, futures or order placement.
- Implements ticker, order book, market stats, available symbols and OHLCV.
- Uses Decimal for OHLCV parsing and explicit quote-unit metadata.
- Keeps Nobitex spot reference field distinct from derivatives mark price.
- Declares spot capabilities only.
- Existing focused tests: 15 passed (2026-12-13).

Do not widen this provider's responsibility to include account credentials or execution.

## 4. Findings / engineering gaps

### P0 — resolve before expanding use
1. Preserve strict product boundary: SPOT != MARGIN != PERPETUAL_FUTURES.
2. Review quote-unit normalization for each endpoint independently. Current OHLCV path multiplies IRT/UDF prices by 10 to canonical IRR; ticker and order-book paths must retain correct endpoint-specific source-unit semantics. Do not blindly apply the OHLCV multiplier to stats/order-book.
3. Ticker and order-book public payloads are converted to float in returned dictionaries. This is acceptable only for display/legacy analytics; risk/valuation contracts must preserve Decimal or validated decimal strings until the canonical boundary.
4. Add request correlation, received_at, source timestamp, payload hash and schema/version metadata where endpoint evidence supports them.
5. Harden transport errors: preserve HTTP status, redact response bodies that may contain private details, distinguish timeout/network/rate-limit/API/schema errors.
6. Add explicit rate-limit/backoff policy. Never retry non-idempotent private writes automatically.
7. Add input validation for timeout, symbol, timeframe and query bounds; bool must not pass as integer limits.

### P1 — isolated private account adapter
Create a separate package/module, not methods on the spot provider:
- `NobitexAuthConfig`: env-only credential names; no secret values in config files.
- `NobitexSigner`: Ed25519 key parsing and deterministic signing of the exact request target/body.
- `NobitexPrivateHTTP`: private read transport with clock skew guard, timeout, status mapping and redaction.
- `NobitexMarginAccountProvider`: read-only wallet, active positions and delegation limits.
- Typed Decimal models for balances, liabilities, collateral, leverage, side and position identity.
- Missing/unknown fields remain UNKNOWN/None and must never silently become numeric zero.
- No withdrawal, transfer, order placement or account mutation methods in v1.

### P2 — future execution research (not authorized by this specification)
Only after official endpoint semantics, request signing, order lifecycle, cancel/replace, partial fill, stop/TP behavior and reconciliation are independently validated:
- a separate execution adapter;
- explicit idempotency/client-order IDs;
- query-before-retry for ambiguous timeouts;
- paper-first execution;
- exchange state reconciliation;
- no live route by default.

## 5. Canonical Atlas data contracts

### Public market data
Use existing Atlas `MarketDataProvider` and `OHLCV` contracts.
Required invariants:
- symbol and timeframe normalized;
- provider identity preserved;
- timezone-aware UTC timestamps;
- Decimal values for canonical financial data;
- endpoint-specific quote-unit conversion explicitly declared;
- OHLC invariants checked;
- stale/future/duplicate observations rejected or quarantined;
- SPOT reference price never mapped to futures mark price.

### Private margin account data
Private account data must be a separate security domain and a distinct contract:
- provider = `nobitex`;
- account_scope = `margin`;
- instrument_type = `MARGIN`;
- source timestamp and received timestamp;
- currency and denomination;
- available balance, total balance, collateral and liability as separate Decimal fields;
- position ID, symbol, side, quantity, entry/mark/liquidation fields only when explicitly present at source;
- unknown fields remain null with an explicit quality state;
- raw payload hash and redacted provenance.

Do not broadcast private account data to APEX or ChartAnalyzer by default. Publish only an explicitly authorized, minimized risk view through Atlas.

## 6. Security and operational rules

- Credentials are environment/secret-store only; never print, persist in probe JSON, or include in exception messages.
- Require read-only API permissions for the account adapter.
- Reject missing key, invalid key, timestamp skew, malformed signature response and unknown account scope.
- Use a single clock source and enforce maximum timestamp skew.
- Separate public and private HTTP clients.
- Redact API key, signature, private key, wallet identifiers and account identifiers from logs.
- GET retries may be bounded and jittered for 429/temporary transport errors.
- Do not automatically retry POST/PUT/DELETE; resolve ambiguous state first.
- Circuit-break repeated upstream failures and expose health state.
- DRY_RUN remains true; no order endpoints in v1.
- No Binance integration.

## 7. Acceptance test matrix

### Authentication / signer
- PEM and base64 key fixtures;
- 32-byte seed and supported 64-byte representation;
- invalid base64, wrong length and wrong key type rejected;
- exact method/path/query/body signing;
- URL-safe Base64 padding behavior verified against live read-only probe evidence;
- timestamp skew rejected;
- secrets absent from logs and serialized outputs.

### HTTP transport
- 200 valid JSON;
- non-object JSON;
- malformed JSON;
- 401/403 auth failures;
- 429 with bounded backoff;
- 5xx/network timeout;
- no retries for non-idempotent requests;
- sanitized errors.

### Account models
- empty wallet list != zero balance;
- missing balance != zero balance;
- negative/NaN/Infinity rejected;
- Decimal precision retained;
- unknown leverage/liquidation values remain unknown;
- positions deduplicated by stable exchange ID;
- stale and future timestamps rejected.

### Integration
- public market data tests remain green;
- private read-only probe runs only when explicitly enabled;
- no private credentials required for public tests;
- no order endpoint called;
- no account state mutation;
- APEX and ChartAnalyzer receive only Atlas canonical contracts.

## 8. Implementation sequence

1. Keep existing Atlas public SPOT provider and its test contract intact.
2. Fix/extend endpoint-specific unit and provenance tests without changing the current public API unexpectedly.
3. Add signer and private HTTP transport as isolated, read-only modules.
4. Add typed margin account models and account adapter.
5. Add a sanitized read-only probe command that emits no secrets or raw private payloads.
6. Add Atlas API publication with explicit authorization and data minimization.
7. Run focused tests, full Atlas test suite, Ruff and compileall.
8. Only after all gates pass, consider enabling the account adapter in a controlled runtime. Do not restart existing services without explicit process-specific approval.

## 9. Current decision

Status: `PUBLIC_SPOT_READ_ONLY_READY_FOR_RESEARCH`.
Private margin adapter: `NOT_IMPLEMENTED`.
Futures support through Nobitex: `NOT_ESTABLISHED`.
Order execution: `NOT_IMPLEMENTED / NOT_AUTHORIZED`.
Live trading: `DISABLED`.

This document is an engineering design baseline, not a claim of production readiness.
