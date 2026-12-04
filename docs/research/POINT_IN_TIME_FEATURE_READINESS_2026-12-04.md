# Point-in-Time Feature Builder & Dashboard Readiness — 2026-12-04

## Implementation

Added:

- `atlas/research/point_in_time_features.py`
- `atlas/research/strategy_readiness.py`
- `tests/test_point_in_time_features.py`
- `tests/test_strategy_readiness.py`

The builder uses the existing OHLCV contract where `timestamp` is candle open time. It admits only fully closed candles, requires one explicit source/venue, rejects mixed symbols/timeframes, duplicates and gaps, requires at least 60 bars, and enforces a default maximum data age of two candle intervals. Historical replay can set `as_of` to the historical decision timestamp; this does not relax source, closure, gap, or duplicate validation.

The feature snapshot includes EMA 9/21, momentum 5/20, RSI 14, MACD histogram, ADX, ATR%, volume ratio, breakout context, exact source, closed-bar count, dataset SHA-256, feature version, and data age. The resulting feature mapping is compatible with the typed strategy contract and existing `trend_strategy` primitive. All outputs remain `RESEARCH_ONLY`.

## Dashboard

Added a read-only `/api/strategy-readiness` endpoint and a bilingual Point-in-Time Data Readiness panel in Treasury. It reports per-symbol/timeframe/source status, closed-bar count, age and reason for blocks. It does not write signals, register bots, alter allocations, enable dispatch, or authorize execution.

## Live database inspection

Inspected the Android research SQLite database for BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT and DOGEUSDT on 15m and 1m. The selected Bitget histories each supplied a 200-candle contiguous sample; the live-age probe showed approximately 438 seconds for 15m and 18–78 seconds for 1m at inspection time, within the two-interval freshness threshold. This confirms data readiness for this feature contract only, not profitability or complete Futures risk readiness. The inspected 1m history contained only about 384–385 stored rows per symbol, materially shorter than the 15m history.

## Safety

- Exact venue separation; no cross-venue substitution.
- No Binance path added.
- No order or dispatch integration.
- `execution_authorized=false`, `dispatch_enabled=false`.
- Paper-only architecture and existing Kill Switch are unchanged.
- Registry remains empty unless a separately verified, explicitly registered paper strategy is approved.

## Validation

The focused validation suite includes point-in-time features, strategy contract, dataset snapshots, OHLCV storage and readiness reporting. Run:

```bash
python -m pytest -q tests/test_point_in_time_features.py tests/test_strategy_contract.py tests/test_dataset_snapshot.py tests/test_ohlcv_store.py tests/test_strategy_readiness.py
python -m py_compile atlas/research/point_in_time_features.py atlas/research/strategy_readiness.py atlas/research/strategy_contract.py mobile_server.py
```

Readiness means input data passed structural/time/source gates. It is not a strategy edge certificate, OOS result, or bot eligibility approval.

## Final verification

- Focused Python suite including `tests/test_mobile_server.py`: **119 passed**.
- `py_compile` passed for the new research modules and `mobile_server.py`.
- Dashboard inline JavaScript passed `node --check`.
- Authenticated HTTP smoke test: `/api/strategy-readiness` returned HTTP 200, 10/10 symbol/timeframe records were `READY_RESEARCH_ONLY`, and both `execution_authorized` and `dispatch_enabled` were false.
- Android LAN server restarted cleanly and health check passed at `192.168.1.103:8765` (PID 8680 at verification).
- Runtime bot registry remained an empty list (`[]`).
- No commit or push was performed; all pre-existing local changes were preserved.
