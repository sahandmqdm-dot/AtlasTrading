# VWAP Engine — Research Specification

## Implemented
- `atlas/analysis/vwap.py`: cumulative, explicit-session, anchored and rolling VWAP.
- Volume-weighted population standard deviation and configurable deviation bands.
- Signed percentage distance from VWAP.
- Validation for OHLCV, timestamps, zero-volume windows and explicit timezone-aware anchors.
- `atlas/analysis/engine.py`: exposes window-anchored VWAP, ±1σ/±2σ bands, signed distance, last-step VWAP slope and anchor timestamp in each MarketScan context.

## Semantics and limitations
- The integrated `window_vwap` starts at the first candle supplied to `analyze_candles`. It is not labelled as exchange-session VWAP and must not be interpreted as a full-day/session VWAP unless the input window truly starts at that session boundary.
- The standalone session/anchored modes require an explicit timezone-aware start time.
- OHLCV candle volume is used. It is not trade-level VWAP and does not prove buyer/seller aggressor flow.
- Results are provider- and instrument-specific. Do not combine volumes from different venues without a documented aggregation method.
- VWAP bands describe weighted dispersion, not guaranteed reversal zones or Gaussian confidence intervals.
- The indicator is advisory research evidence only. It does not authorize orders or override the global data-quality, risk, or execution safety gates.

## Validation
- Focused VWAP + analysis-engine tests: 29 passed.
- Full Android/Termux test suite after integration: 960 passed.
- `python -m compileall -q atlas tests`: passed.
- Ruff unavailable in current Termux environment; lint status not verified.
- Trading safety flags remain `DRY_RUN=True` and `LIVE_TRADING_ENABLED=False`.

## Not yet completed
- No dashboard rendering or chart overlay has been wired yet.
- No multi-timeframe VWAP confluence or specialist-agent weighting has been enabled yet.
- No backtest edge claim has been made. Net-of-fees/funding/slippage walk-forward evaluation is still required.

## Engine-level VWAP diagnostics (2026-12-01)

MarketScan.context now exposes read-only diagnostics derived from the ordered OHLCV window supplied to the engine:

- window_vwap_position: above, below, at, or unavailable.
- window_vwap_slope_direction: rising, falling, flat, or unavailable.
- window_vwap_cross: reclaim, rejection, none, or unavailable.
- window_vwap_volume_confirmed: true only when the latest supplied candle has positive volume and its volume is at least 1.5x the mean volume of the preceding 20 candles.
- window_vwap_neutral_band_pct: current neutral tolerance (0.02%).

Cross events compare the previous close with the previous cumulative VWAP and the latest close with the latest cumulative VWAP. This is a close-confirmed cross diagnostic, not an intrabar event. The engine's caller must supply closed candles only; the engine does not infer a provider-specific candle-finality flag. A cross and its volume confirmation remain separate fields; no combined trade signal, probability, agent weight, or order authorization is created.

Regression coverage includes both reclaim and rejection, volume confirmation, zero-volume windows, and insufficient prior cumulative volume. These are descriptive research features and have no demonstrated predictive edge yet.

## Android dashboard presentation (2026-12-01)

The read-only 15-specialist panel now renders VWAP price (using the dashboard's
selected USD/Toman/IRR display conversion), position, signed distance, slope,
close-confirmed cross, latest-candle volume confirmation, and anchor timestamp.
The endpoint already returns the engine market_context; API regression tests now
assert the VWAP contract. The panel labels this information as research-only and
does not create a trade action or change the specialist vote/weighting.

## UTC session VWAP (2026-12-02)
- calculate_vwap(mode=session) resets cumulative price-volume and volume at a configurable UTC hour (session_start_hour_utc, default 0).
- mode=anchored remains the explicit one-time timestamp anchor; mode=cumulative remains the legacy supplied-window calculation.
- The ICT streaming evaluator and matched A/B/C OOS backtest accept vwap_session_start_hour_utc; the OOS default is 00:00 UTC and reports the anchor.
- The backtest uses completed candles and resets only when the observed candle timestamp crosses the configured UTC session boundary. It does not infer local exchange sessions or DST.
