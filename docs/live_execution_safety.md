# Live execution control plane

## Current release boundary

Atlas remains **research and paper-only**. `core/exchange.py` continues to reject all live order placement, `atlas.safety.live_execution_check()` continues to deny live execution, and the dashboard must not report a live order path as available.

`atlas.execution_control.LiveExecutionController` is a safety-control foundation only. It does not contain an exchange client, API authentication, a broker adapter, or an order-submission method. A successful authorization grant is **not** evidence that an order was sent or filled.

## State model

- `PAPER`: default process state when `DRY_RUN=True`.
- `LIVE_DISARMED`: live-capable controller exists but is not armed.
- `LIVE_ARMED`: all server-side readiness checks passed and an operator explicitly armed the controller.
- `HALTED`: emergency stop is latched; tickets and grants are invalidated.

The current application cannot enter `LIVE_ARMED`: `DRY_RUN` defaults to true and `live_release_enabled` defaults to false. These are constructor-level release controls, not user-editable dashboard flags or environment-variable overrides.

## Required readiness checks

Before a future production release, the trusted server must verify all of the following:

1. Authenticated operator with a fresh session and step-up confirmation.
2. Exchange connection and account identity.
3. Account balance and open positions can be read.
4. Trade permission exists; withdrawal permission is absent.
5. API key is restricted to the deployment IP where supported.
6. Account and jurisdiction are eligible for the selected venue and product.
7. Risk engine and portfolio limits are healthy.
8. Critical market data is fresh and complete.
9. System clock is synchronized.
10. The venue-specific instrument metadata, tick size, lot size, minimum notional, margin mode and position mode are known.

Browser-supplied booleans must never be accepted as proof of readiness.

## Per-order authorization

A future broker integration must follow this exact sequence:

1. Build an immutable `OrderIntent` from the server-side strategy proposal.
2. Run data-integrity, position, leverage, margin, concentration, loss-limit and portfolio-risk checks.
3. Calculate a conservative notional estimate and enforce a server-side maximum.
4. Display the exact symbol, side, quantity, order type, limit price, reduce-only flag, estimated notional, fees and slippage.
5. Require a separate explicit confirmation for that exact order.
6. Confirm the ticket has not expired and the order payload has not changed.
7. Consume the one-use `ExecutionGrant` immediately before one broker submission attempt.
8. Reconcile the asynchronous exchange response with private order/position updates. An HTTP acknowledgement is not a fill.
9. Persist the request, response, exchange order ID, fills, fees, funding, state transitions and operator identity in an append-only audit log.

Never automatically retry an order-create request after an ambiguous timeout. Query by the client order ID first; otherwise a retry can create a duplicate position.

## Emergency stop

The emergency stop is a latched state transition. It invalidates pending tickets and grants and prevents new submissions. A reset returns the controller to `LIVE_DISARMED`; it never re-arms automatically.

A production kill switch must be durable and shared across all workers, survive process restarts, and coordinate with the exchange. It should block new exposure first. Canceling open orders and managing existing positions require separate, explicitly tested policies; a kill switch must not blindly market-close positions.

## Exchange connection policy

- Keep Binance excluded.
- Start with a dedicated exchange demo/test environment and a dedicated API key.
- Use only Read + Trade permissions if required; never grant Withdraw, transfer, borrow, or other unrelated permissions.
- Apply IP allowlisting and separate credentials per environment.
- Do not paste credentials into chat, GitHub, logs, screenshots or source files.
- Keep production and demo endpoints, credentials and account state strictly separated.
- Do not infer futures support from spot market-data support.

For OKX, demo trading requires its simulated-trading request header and demo-specific API key. For Bybit, the order-create acknowledgement is asynchronous and must be reconciled with subsequent order/fill updates. Regional account and API eligibility must be verified before selecting a production endpoint.

## Release gates still outstanding

- Persistent, authenticated backend control endpoint with CSRF/session protection and step-up authentication.
- Durable cross-process kill switch and append-only audit storage.
- Venue-specific account, instrument and position-mode validation.
- Demo/Testnet order adapter and reconciliation tests.
- Fault-injection tests for timeouts, duplicate requests, partial fills, rejects, disconnects and restart recovery.
- Independent risk limits, daily loss stop, maximum leverage/notional, per-symbol exposure and reduce-only close path.
- Security review and explicit operator approval before any production release.

Until all release gates are implemented and tested, the live switch must remain visibly locked and no live order may be sent.

## Dashboard mode switch

The Streamlit dashboard has a default-OFF `درخواست فعال‌سازی معاملات واقعی` switch. It records an operator request in the current Streamlit session and asks the controller to arm. In this release the request is rejected by the immutable `DRY_RUN=True` and `live_release_enabled=False` guards; the displayed active mode therefore remains `PAPER`. The switch is not a production enablement control and does not create an exchange connection.

The dashboard also exposes an emergency-stop latch and a separately confirmed reset. The current controller instance is stored in Streamlit session state, so it is only session-scoped; it is not durable across process restarts, sessions, or multiple workers. Production deployment must move execution state and the kill-switch latch into a shared authenticated backend with durable storage.
