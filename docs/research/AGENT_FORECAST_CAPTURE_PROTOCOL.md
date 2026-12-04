# Agent Forecast Capture Protocol

## Purpose

Persist the forecasts produced by the deterministic specialist engine so each specialist, the orchestrator and the final adjudicator can be evaluated independently. This is a forecast journal, not a trade journal and not an execution interface.

## Capture point

The `/api/agent-engine` endpoint records only after:

1. A single verified linear-futures provider has returned a coherent, completed OHLCV batch.
2. The market-data quality gate allows analysis.
3. An audit envelope exists for the specialist run.
4. The latest source candle is fully closed at the actual forecast timestamp.

Failed specialists are excluded. Ineligible/HOLD outputs are retained as HOLD with zero directional confidence; they are not silently converted to LONG/SHORT. Each valid scan stores the 15 specialists (where successful), orchestrator consensus and final adjudicator, for 1, 4 and 12 future bars.

## De-duplication and timing

`source_candle_ts_ms` identifies the latest source candle. A partial unique index deduplicates by symbol, timeframe, horizon, agent, provider, model and source candle. Repeated dashboard requests on the same candle do not inflate sample counts. `created_ts_ms` records actual capture time; the resolver excludes any candle already in progress at that time and requires consecutive fully closed future candles.

## Outcome interpretation

The outcome is directional correctness against the close after the requested horizon. It is not a simulated fill or net PnL. The journal does not model fees, funding, spread, slippage, queue position or latency. Heuristic confidence values are not calibrated probabilities; Brier score and calibration bins are diagnostic only. Different horizons are reported separately because their outcomes overlap and are not independent samples.

## Automated resolver

`scripts/android/ai_outcome_worker.py` runs a single-instance, read-only worker. It uses public Bitget → OKX → Bybit linear-futures OHLCV fallback, checks closed candles and data continuity, and resolves matured horizons. Missing or incomplete data stays pending. The router intentionally excludes a still-forming candle. Therefore the resolver keeps a forecast pending until the first fully post-prediction candle has CLOSED; only after that close deadline can its absence be classified as a data gap. It does not use API keys or private endpoints and cannot place orders.

Start on Android / Termux:

```bash
cd ~/AtlasTradingAI
python scripts/android/ai_outcome_worker.py --interval-seconds 300 --limit 500
```

Stop with Ctrl+C or `kill -TERM <pid>`. State and logs:

- `runtime/state/ai_predictions/outcome-worker-state.json`
- `runtime/state/ai_predictions/outcome-worker.lock`
- `runtime/logs/ai-outcome-worker.jsonl`

## Scheduled forecast capture

`scripts/android/ai_forecast_capture_worker.py` runs independently of dashboard traffic and periodically evaluates a fixed market universe (default: BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT and DOGEUSDT) on 15m candles. It uses the same public Bitget → OKX → Bybit provider order, applies the same quality/audit gates and writes only forecasts. Source-candle de-duplication makes repeated cycles idempotent. The default 900-second interval avoids repeated full specialist scans within one 15m candle.

Start on Android / Termux:

```bash
cd ~/AtlasTradingAI
python scripts/android/ai_forecast_capture_worker.py --interval-seconds 900 --timeout-seconds 6
```

State and logs:

- `runtime/state/ai_predictions/capture-worker-state.json`
- `runtime/state/ai_predictions/capture-worker.lock`
- `runtime/logs/ai-forecast-capture-worker.jsonl`

The resolver batch limit defaults to 500 (maximum 5,000) so one busy market cannot monopolize small batches while other symbols remain pending.

## Promotion restrictions

No agent weight, threshold, strategy or execution state is changed by capture or resolution. A minimum sample count is not proof of an edge. Promotion requires untouched out-of-sample periods, per-symbol and per-regime reporting, uncertainty intervals, dependence controls and full execution-cost modeling. `DRY_RUN=True` and `LIVE_TRADING_ENABLED=False` remain mandatory.

## UTC day-block scorecard gate (2026-12-02)

- Raw forecast rows are not treated as independent observations. All symbols and forecasts whose source candle belongs to the same UTC calendar day are grouped into one daily time block.
- The scorecard reports both raw directional accuracy and mean UTC-day block accuracy. Its Wilson lower confidence bound is computed from daily blocks, not raw rows, preserving fractional daily accuracy rather than rounding each day to a binary win/loss.
- Agent ranking requires both at least 100 resolved directional forecasts and at least 30 UTC day blocks per agent and horizon. Horizons remain separate.
- For legacy rows without `source_candle_ts_ms`, the UTC day is derived from `created_ts_ms`; current rows use the source candle timestamp.
- This reduces same-day cross-asset pseudo-replication and intraday dependence. It does not prove independence between adjacent days; a moving/block-bootstrap study remains required before any agent-weight change.
- The endpoint and dashboard expose the day-block count and block accuracy. These are advisory diagnostics only; no ranking threshold grants trading permission or changes weights.


## Moving-block bootstrap diagnostics (2026-12-02)

The advisory scorecard now supplements its day-block Wilson lower bound with a deterministic moving-block bootstrap over contiguous UTC calendar days. Default block length is 3 days and default resamples are 2,000. Missing calendar days split runs; candidate blocks never bridge gaps. At least 30 observed UTC day blocks and at least one valid contiguous window are required for an interval. The report exposes the percentile 95% interval, bootstrap probability that mean daily block accuracy exceeds 50%, and a status explaining why an interval is unavailable.

This bootstrap is descriptive uncertainty analysis, not proof of independent observations, a strategy edge, profitability, or permission to alter agent weights. It is not used in ranking; the existing Wilson/Brier ranking gate remains unchanged pending larger out-of-sample evidence and additional dependence checks.
