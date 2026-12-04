# Atlas Trading AI

**Futures research, market intelligence, backtesting, and paper simulation**

Atlas Trading AI is a modular, Windows-friendly research dashboard for cryptocurrency derivatives. It combines public market-data adapters, deterministic specialist analysis, data-quality gates, risk checks, backtesting, and a virtual paper-trading journal.

> **Risk notice:** Experimental research software—not financial advice, a broker, or a production trading system. No signal accuracy or returns are guaranteed. Live exchange order execution is disabled.

## Features
- 15 deterministic specialists with role-specific assessments. These are rule-based modules, not 15 independent LLMs.
- Weighted research consensus, quorum/margin checks, veto-first risk and data-quality gates, independent adjudication.
- Public derivatives context: funding, open interest, order book, liquidation snapshots, sentiment and instrument tiers when supported.
- Modular market-data adapters: OKX linear swaps, Bybit public spot/linear, and Nobitex public spot.
- Nobitex scanner ranks markets within quote-currency groups; RLS and USDT turnover are not directly compared.
- Price comparison primitives reject stale, duplicate, incompatible-unit and incompatible-market quotes.
- Candle-based backtesting and rolling walk-forward research with fees, slippage and funding inputs.
- Paper positions, simulated fills, fixed virtual sizing, SQLite trade/event journal.
- Streamlit dashboard with research scan, charts, specialist telemetry and manual scans.

## Safety and limitations
- Binance is intentionally excluded.
- Nobitex integration is Spot-only. No Nobitex futures capability is assumed.
- Public market-data adapters do not require API credentials.
- Live execution safety defaults are DRY_RUN=True and LIVE_TRADING_ENABLED=False. Live order requests are rejected.
- Paper trading does not call exchange order endpoints.
- Research/paper interfaces do not read exchange wallets, account equity, deposits or live positions.
- Paper size is fixed virtual quote notional, not account-derived.
- The historical backtest does not replay the complete live 15-specialist consensus and all historical derivatives evidence.
- Data coverage, fees, slippage, contract rules, and provider reliability can materially change results. Passing tests is not evidence of profitability.

## Requirements
- Windows 10/11 (native Windows setup is the quick-start path)
- Python 3.12
- Internet access for public market-data endpoints
- Docker and WSL are not required

## Quick start (PowerShell)
Clone and run from the repository root:

    git clone https://github.com/sahandmqdm-dot/AtlasTrading.git
    cd AtlasTrading
    py -3.12 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install --upgrade pip
    pip install -r requirements.txt
    Copy-Item .env.example .env

Replace the sample APP_SECRET in .env with a long, unique local secret. Never commit .env or credentials.

Start the dashboard:

    streamlit run app.py

Streamlit prints a local URL (typically http://localhost:8501).

## Configuration
Review .env.example. Main settings include APP_ENV, APP_SECRET, safety flags, provider selection, data-freshness threshold, optional ChartAnalyzer integration and optional AI advisory routing (disabled by default).

Do not expose the dashboard to the public internet without authentication, TLS, rate limiting, secrets management, monitoring and a deployment security review.

## Provider scope
| Provider | Adapter scope |
|---|---|
| OKX | Public derivatives data; supported endpoints depend on instrument/region |
| Bybit | Public Spot/linear data; network availability varies |
| Nobitex | Public Spot ticker, order book, symbols, candles and scanner |
| Alternative.me | Broad-market Fear & Greed index, not asset-specific |

Capabilities must be verified per provider/instrument. Missing or stale critical data should block/downgrade analysis rather than be guessed.

## Architecture
- app.py: Streamlit dashboard
- atlas/agents: 15 deterministic specialists and orchestration
- atlas/analysis: consensus, validation, adjudication and history
- atlas/ai: optional advisory router (disabled by default)
- atlas/backtesting: backtest and walk-forward engines
- atlas/execution: paper executor
- atlas/market_data: public provider adapters and market scanner
- atlas/trading: signals, risk, sizing, paper positions and ledger
- atlas/ui: dashboard visualizations
- core: execution safety boundary
- tests: automated tests

## Development checks
Run these in the activated virtual environment:

    python -m pytest -q
    ruff check .
    python -m compileall -q atlas core app.py
    git diff --check

CI runs on Windows/Python 3.12. Tests use deterministic fixtures and mocked providers; passing tests do not imply provider availability or strategy profitability.

## Contributing and security
See CONTRIBUTING.md and SECURITY.md before proposing changes or reporting vulnerabilities.

## Project status
Active development. APIs, research logic and data coverage may change. This baseline is intended for local research and paper simulation.

## License
No open-source license has been selected. Until a license is added, no open-source reuse rights are granted. Please contact the maintainer for permission.
## Research Engine Updates

- Candle-close Equity Curve snapshots track realized/unrealized PnL, cumulative fees/funding, peak equity and drawdown.
- Walk-forward candidate selection uses normalized return, capped profit factor, bounded per-trade Sharpe and drawdown penalties, with a minimum training trade preference.
- Futures stress scenarios cover adverse price gaps, funding shocks, liquidity-scaled slippage, estimated fees and liquidation-price crossings.
- The dashboard includes an interactive isolated-futures stress panel; scenarios are hypothetical and send no orders.

## Stress and equity-model limitations

Equity snapshots are candle-close based. OHLC candles cannot reliably reconstruct intrabar high/low ordering, so this is not an intrabar liquidation simulator. Futures stress outputs are sensitivity estimates for isolated linear contracts and are not exchange liquidation quotes or live mark-price checks.
- Continuous market scanning is disabled by default; enable it explicitly to avoid unnecessary provider polling or repeated requests when feeds are unavailable.
- Explicit paper-entry buttons are gated by a fresh Mark Price, exchange risk tiers, data quality and adjudicator direction; paper stops/targets are checked only on fresh dashboard scans.


## Scenario Optimization Engine v1

`atlas.trading.scenario_optimizer` provides a deterministic SHORT-only 1H benchmark for comparing aggressive, pullback and breakdown plans. It validates candle integrity, symbol/timeframe consistency, duplicate timestamps and gaps; calculates ATR and prior swing structure; derives a structural stop above the greater of prior swing high and supplied resistance; computes three support targets, weighted R:R, and cost-aware position size from a fixed account-risk budget.

The engine is a research calculator only: `authorization` remains `WAIT`, and it has no exchange/order interface. The caller must validate source provenance, live freshness, mark price, contract specifications, funding and market-data quality before presenting a live-market assessment. The supplied resistance/support levels are hypotheses, not automatically discovered levels. R:R does not model fill probability, partial-fill behavior, gap-through-stop losses or liquidation mechanics.

Benchmark fixture: ZEC/USDT, 1h, SHORT; draft Entry 756, SL 768.09, TP2 731.81; resistance 780-800; supports 750/731/703; risk budget 0.5% of 10,000 quote-currency equity. The fixture tests the optimizer mechanics, not current ZEC market conditions or profitability.


## Android / Termux runtime

The lightweight mobile dashboard is read-only. Manage it from Termux:

```bash
bash scripts/android/start.sh
bash scripts/android/status.sh
bash scripts/android/stop.sh
```

See [`docs/ANDROID_TERMUX.md`](docs/ANDROID_TERMUX.md) for runtime, network-binding, and safety details. Do not expose the unauthenticated dashboard outside a trusted private network.
