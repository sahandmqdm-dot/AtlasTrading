# Bybit Demo Execution Protocol

## Scope and isolation

Atlas has two explicit sandbox clients: Bybit **Demo Trading** (`https://api-demo.bybit.com`) and the separate **Testnet** (`https://api-testnet.bybit.com`). Each client is pinned to its own host and credential names; neither can target `api.bybit.com`. There is no automatic fallback between the environments.

On the Android network used for this run, the public Demo host returned HTTP 403 from CloudFront while the Testnet market-time endpoint returned HTTP 200. Therefore, the currently reachable execution smoke path is Testnet. Demo remains implemented but unavailable from this network until that 403 is resolved.

Official documentation: https://bybit-exchange.github.io/docs/v5/demo

The Demo account is isolated from the real account. Create Demo keys only after switching the Bybit website to Demo Trading. For Testnet, create a separate key on the Testnet site. Never use a production API key in Atlas. Demo order history is retained for seven days and the Demo API does not expose every mainnet feature.

## Current implementation boundary

`atlas/execution/bybit_demo.py` (shared restricted surface for `BybitDemoClient` and `BybitTestnetClient`) supports only:

- Read Demo USDT wallet balance.
- Read USDT linear positions and order status.
- Submit a capped `PostOnly` limit order, with a hard notional cap of 25 USDT.
- Request cancellation by `orderId` or `orderLinkId`.

It deliberately does not implement market orders, leverage changes, withdrawals, transfers, or a host override. Order creation is asynchronous; an acknowledgement is not proof of a fill. The smoke command re-queries order status after cancellation. A network timeout during order creation is never retried automatically; inspect Demo order history before retrying.

This Demo client is separate from `core/exchange.py`. The production guard must remain:

```python
DRY_RUN = True
LIVE_TRADING_ENABLED = False
```

## Local setup on Android / Termux

Create a Demo-only API key in the Bybit Demo Trading account, then set the values locally in the Termux shell. Do not paste credentials into ChatGPT, source files, screenshots, logs, or Git commits.

```bash
cd ~/AtlasTradingAI
# Current reachable environment: Testnet
export BYBIT_TESTNET_API_KEY='YOUR_TESTNET_KEY'
export BYBIT_TESTNET_API_SECRET='YOUR_TESTNET_SECRET'
python scripts/android/bybit_demo_smoke.py --environment testnet --check-account

# Optional Demo Trading credentials, only if api-demo.bybit.com is reachable:
# export BYBIT_DEMO_API_KEY='YOUR_DEMO_KEY'
# export BYBIT_DEMO_API_SECRET='YOUR_DEMO_SECRET'
# python scripts/android/bybit_demo_smoke.py --environment demo --check-account
```

The account check is read-only. Only after that succeeds, an explicitly requested tiny PostOnly create/cancel smoke test can be run. The notional is capped at 25 USDT:

```bash
python scripts/android/bybit_demo_smoke.py --environment testnet \
  --place-and-cancel --symbol SOLUSDT --side Buy \
  --qty 0.1 --price 65.00 --order-link-id atlas-demo-smoke-001
```

The example uses SOLUSDT because the current Testnet instrument rules report a 0.1 SOL minimum quantity and 5 USDT minimum notional; BTC minimum quantity would exceed this client’s 25 USDT cap at current Testnet prices. Recheck instrument filters and current order-book prices before each test. Use a unique `order-link-id` each time. If cancellation cannot be confirmed, inspect the Demo account and cancel any remaining order manually. This smoke test does not validate market fills, slippage, funding, or profitability.

## Prediction evaluation is separate

Previous Atlas signal predictions are evaluated against fully closed historical Bitget OHLCV, not against Demo fills. Testnet (or Demo Trading when reachable) is for order lifecycle and execution-interface tests. The two datasets must not be mixed into one performance metric.
