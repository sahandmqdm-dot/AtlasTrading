# WebSocket L2 Capture Diagnostics — 2026-12-03

## Scope

This note records the follow-up audit and overlap replay after the first books50 capture run. It is not a strategy promotion report.

## Audit implementation update

Updated `scripts/android/futures_l2_ws_audit.py` to separate three different claims:

1. **Execution-data gate:** latest persisted quote is fresh by both exchange timestamp and receive timestamp; sequence continuity is valid; every authorized snapshot has the configured bid/ask depth.
2. **Historical capture gate:** sequence and depth remain valid, the persisted sample spans the required duration, and no inter-snapshot gap exceeds the configured maximum.
3. **Strategy promotion:** remains hard-coded false in this audit. Data quality is not evidence of alpha.

New audit fields include persisted span, median/p95 persistence interval, maximum persisted gap, gaps over threshold, estimated sampling density, latest quote age, and latest snapshot receive age. This also prevents a recent receive timestamp from masking an old exchange timestamp.

Defaults: 2-second expected persistence interval, 10-second maximum gap, 1-hour minimum span, 10-second quote age, and 50 levels per side.

## Latest WebSocket audit

All five symbols passed sequence integrity and 50x50 depth coverage. The observed persisted history was approximately 30.8 minutes, so the one-hour historical capture gate correctly remained closed.

| Symbol | Snapshots | Span (s) | Median interval (s) | Max gap (s) | Quote age (s) | Sequence | Freshness | Depth | Historical gate |
|---|---:|---:|---:|---:|---:|---|---|---|---|
| BTCUSDT | 859 | 1847.7 | 1.101 | 144.739 | 9.436 | PASS | PASS | PASS | FAIL |
| ETHUSDT | 849 | 1847.8 | 1.142 | 144.721 | 9.335 | PASS | PASS | PASS | FAIL |
| SOLUSDT | 845 | 1846.6 | 1.177 | 144.739 | 10.482 | PASS | FAIL | PASS | FAIL |
| XRPUSDT | 851 | 1847.7 | 1.143 | 144.719 | 9.444 | PASS | PASS | PASS | FAIL |
| DOGEUSDT | 839 | 1845.7 | 1.140 | 144.743 | 11.435 | PASS | FAIL | PASS | FAIL |

The overall current execution-data gate was false because SOL and DOGE exceeded the 10-second exchange quote-age limit. The historical capture gate was false for all symbols because the sample had not reached one hour and each symbol contained a roughly 145-second maximum gap. This audit was generated before the stale-frame handling correction and worker restart below; it is a baseline report, not a post-fix acceptance audit.

## Root-cause evidence

The original collector log contained repeated `stale_stream_resync` events when an update arrived with exchange age just over 10 seconds (observed examples approximately 10.0–11.7 seconds). The original behavior closed the entire shared WebSocket connection, invalidated all five local books, and reconnected. This converted one symbol's stale event into a gap for every symbol.

**Implemented correction:** a sequence-valid but stale update is now applied to the in-memory book and sequence-checked, but it is not persisted as an execution-authorized snapshot. The collector logs a throttled `stale_frame_skipped` event and continues processing the shared stream. Other symbols are no longer disconnected just because one symbol's exchange timestamp is stale. Future-dated events remain rejected, and malformed or sequence-invalid books still force a fresh connection/snapshot. The 10-second freshness threshold was not relaxed.

After the code change, the WebSocket worker was restarted as PID 18966. A 30-second post-restart log check showed no `stale_stream_resync`, `connection_error`, or `book_rejected` events. This is an initial smoke observation, not proof of long-run continuity. The worker was still observed around 32.6% CPU in a point-in-time sample, so CPU profiling remains open. Do not extend the capture load or claim lower CPU until measured.

Bitget's official UTA WebSocket depth documentation supports both `subscribe` and `unsubscribe` for `books50`; per-symbol resubscription remains a fallback design if stale timestamps persist continuously.

## Strict overlap replay

Command scope: five symbols, 1-minute bars, 60 loaded candles per symbol, last seven candles evaluated, exact execution source `bitget_linear_ws`, observed ToB required, 10-second maximum quote age, L2 depth sweep required, and funding source `bitget_linear`.

| Symbol | Trades | Observed L2 quotes | Missing L2 quotes | L2 impact (bps) | Net PnL (quote units) | Fees |
|---|---:|---:|---:|---:|---:|---:|
| BTCUSDT | 1 | 2 | 0 | 0.0000 | -0.864373 | 0.100382 |
| ETHUSDT | 2 | 4 | 0 | 0.0000 | -0.424567 | 0.200112 |
| SOLUSDT | 2 | 4 | 0 | 0.0000 | -0.442726 | 0.200126 |
| XRPUSDT | 2 | 4 | 0 | 0.0000 | -0.710946 | 0.200220 |
| DOGEUSDT | 3 | 5 | 0 | 0.1090 | -0.434425 | 0.300049 |
| **Total** | **10** | **19** | **0** | — | **-2.877036** | **1.000889** |

No funding settlement event fell exactly inside these short replay windows, so applied funding was zero. The fee rate was a configured assumption of 0.0005, not a verified account-specific fee tier. Zero impact on four symbols means the simulated quantities consumed only the best displayed level(s) in this sample; it does not establish zero market impact for larger orders.

All five symbols had complete observed ToB/L2 quote coverage for the diagnostic trades. Nevertheless, all five had negative net PnL, the total sample contained only 10 trades, and the evaluation window was seven minutes. This is not a statistically meaningful strategy evaluation or pristine OOS test. Promotion remains disabled.

## Validation and safety

- Targeted tests after stale-frame handling and audit changes: 10 passed (`test_futures_l2_ws_audit.py` and `test_bitget_futures_l2_ws.py`).
- Python compile and `git diff --check`: passed.
- `DRY_RUN=True`; `live_trading_enabled=False`; no order submission path was invoked.
- No Binance data used; Ramzinex SPOT shadow remains excluded from Futures execution evidence.
- No commit or push performed.
