# Atlas Trading AI

**Atlas Trading AI — Futures Research & Paper-Simulation Platform**

A modular, exchange-agnostic research platform for market scanning, technical analysis, risk evaluation, backtesting, and paper trading.

> **Safety boundary:** this repository is research and simulation software. Live order execution is disabled by design. No agent or provider in this baseline can submit a live order.

## Project status

This is the initial project foundation. Exchange adapters and specialist agents are introduced incrementally and must be validated against official exchange documentation before being treated as production-ready.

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
cd C:\AtlasTrading
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
streamlit run app.py
```

## Safety defaults

- `DRY_RUN=true`
- `LIVE_TRADING_ENABLED=false`
- No live-order API methods are implemented.
- Missing, stale, invalid, or unsupported critical data must result in HOLD/REJECT, never a guessed trade.

## Initial architecture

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
- [ ] Market-data contracts and provider capability registry
- [ ] Validated exchange adapters
- [ ] Scanner and technical indicators
- [ ] Specialist agents and veto-based orchestrator
- [ ] Historical backtesting
- [ ] Paper-trading ledger and audit trail
- [ ] Dashboard, observability, and expanded test coverage

## License

License has not yet been selected. All rights reserved by default until a license is added.
