# Atlas Trading AI

**Atlas Trading AI — Futures Research & Paper-Simulation Platform**

A modular, exchange-agnostic research platform for market scanning, technical analysis, risk evaluation, backtesting, and paper trading.

> **Safety boundary:** this repository is research and simulation software. Live order execution is disabled by design. No agent or provider in this baseline can submit a live order.

## Project status

The local Windows dashboard now runs a live research scan: confirmed OKX USDT-swap candles plus current funding, open interest, order-book depth and recent liquidation snapshots are checked and passed to all 15 deterministic specialist agents. This is an early research milestone, not a production trading system. Historical open-interest change, sentiment and the paper portfolio ledger remain incomplete; missing evidence fails closed.

## Supported design

- Python 3.12+
- Windows-native development; no Docker or WSL requirement
- Streamlit dashboard
- Modular market-data providers
- Nobitex as a prioritized provider where its documented endpoints support the requested market-data features
- Other providers can be added behind the same interfaces
- Binance is intentionally excluded
- Research, backtesting, and paper simulation only

**Important:** Do not infer that Nobitex offers futures/perpetual contracts. Derivative capabilities must be explicitly verified per provider and instrument. Unsupported capabilities must fail closed.

## Quick start (PowerShell)

```powershell
cd C:\AtlasTrading-Git
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
streamlit run app.py
```

## Safety defaults

- `core/exchange.py` pins `DRY_RUN = True` and `LIVE_TRADING_ENABLED = False`.
- `place_order()` always raises; no live-order API method or authenticated exchange client exists.
- OKX V5 public linear-swap candles, funding, current open interest, order-book depth and recent liquidation snapshots feed the live research scan; no API key is required.
- Bybit public adapter remains available, but its API returned HTTP 403 from the current network during validation.
- Nobitex public spot data is reachable, but no Nobitex futures capability is assumed or used for perpetual trading.
- Missing, stale, invalid, or unsupported critical data must result in HOLD/REJECT, never a guessed trade.
- Exchange wallet balances, account equity and live positions are not read by the market-analysis pipeline and cannot affect specialist votes or directional consensus. Future paper sizing will use a separate virtual ledger with its own simulated starting capital.

## Quant intelligence upgrades\n\nThe `quant-upgrade-v1` branch introduces independent modules for strict OHLC integrity checks, transparent regime classification, evidence aggregation with source-group de-duplication, and decimal-based paper position sizing/portfolio risk caps. These components are modular and are not yet wired into live order execution. All trading remains paper-only.\n\n## Initial architecture

```text
app.py
atlas/
  config.py
  safety.py
  market_data/
    base.py
    registry.py
  agents/
    base.py
    orchestrator.py
tests/
```

## Development principles

1. Provider capability claims must be evidence-based and instrument-specific.
2. Normalize timestamps to UTC internally.
3. Track source, symbol, timeframe, and freshness for every market-data response.
4. Keep risk vetoes independent from weighted strategy consensus.
5. Treat mock data as development-only; it cannot authorize a signal.
6. Include fees, slippage, funding (when applicable), and realistic fill assumptions in simulations.
7. Never store API secrets in source control.

## Roadmap

- [x] Repository foundation and safety defaults
- [x] Market-data contracts and provider capability registry foundation
- [x] Read-only OKX linear-swap candle adapter
- [x] First live scanner with EMA, RSI, ATR, volume, support/resistance and price-action context
- [x] Fifteen deterministic specialist agents and veto-based orchestrator
- [ ] Additional validated exchange adapters (including Nobitex only for documented supported markets)
- [x] OKX funding, current open-interest, order-book depth and liquidation-snapshot adapters
- [ ] Historical open-interest change and sentiment adapters
- [ ] Paper portfolio ledger and portfolio-capacity approval
- [ ] Historical backtesting
- [ ] Paper-trading ledger and audit trail
- [ ] Dashboard, observability, and expanded test coverage

## License

License has not yet been selected. All rights reserved by default until a license is added.
