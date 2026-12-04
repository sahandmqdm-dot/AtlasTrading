# Futures L2 Continuity Audit — 2026-12-03

## Scope and safety

- Venue/source: Bitget USDT linear perpetual, source key `bitget_linear`.
- Symbols: BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, DOGEUSDT.
- Capture mode: `ATOMIC_REST_FULL_SNAPSHOT`, 50 levels per side, 10-second target interval.
- The collector is public/read-only. Atlas remains `DRY_RUN=True`; `live_trading_enabled=False`.
- REST snapshots are independent atomic observations. They do **not** provide websocket delta sequence continuity, queue position, or matching-engine reconstruction.
- No Binance data is used. Ramzinex SPOT shadow books remain excluded from Futures execution evidence.

## Engineering changes

1. Expanded the Bitget Futures L2 collector from three to five symbols. Current worker PID at validation: 14522.
2. Added `scripts/android/futures_l2_continuity_audit.py`, which reports authorized Futures snapshot count, temporal gaps, interval distribution, exchange-to-receive age, and bid/ask depth coverage.
3. The audit gate requires at least one hour of observation, maximum gap <= 30 seconds, and configured minimum depth on both sides. A short sample cannot pass just because it has a few contiguous rows.
4. Added `tests/test_futures_l2_continuity_audit.py` for revoked-row exclusion and span/gap/depth gate behavior.
5. The collector continues to reject future-dated or stale snapshots. Previously revoked future-timestamp records remain unauthorized; no historical provenance is upgraded.

## Latest capture audit

Generated at 2026-12-03 18:07:20 UTC from `runtime/state/research_90d_clean.sqlite3`.

| Symbol | Authorized snapshots | Span | Median interval | Max gap | Mean exchange age | Depth >=50 both sides | Temporal gate |
|---|---:|---:|---:|---:|---:|---:|---|
| BTCUSDT | 149 | 1,639.1 s | 10.017 s | 121.820 s | 0.287 s | 100% | FAIL |
| ETHUSDT | 149 | 1,639.6 s | 10.034 s | 123.872 s | 0.314 s | 100% | FAIL |
| SOLUSDT | 148 | 1,638.7 s | 9.948 s | 123.867 s | 0.281 s | 100% | FAIL |
| XRPUSDT | 25 | 239.8 s | 9.962 s | 13.421 s | 0.150 s | 100% | FAIL |
| DOGEUSDT | 25 | 239.9 s | 9.936 s | 11.046 s | 0.171 s | 100% | FAIL |

Interpretation:
- All five symbols are now returning authorized Futures L2 snapshots with 50 bid and 50 ask levels.
- Current sampling intervals and exchange timestamp ages are healthy in the latest capture segment.
- BTC/ETH/SOL contain a prior ~122–124 second interruption, so their complete observed windows fail the strict 30-second max-gap rule.
- XRP/DOGE have only about four minutes of data, below the one-hour minimum span.
- Therefore the overall temporal gate is **FAIL**. This is expected fail-closed behavior, not a reason to loosen the thresholds.

## Five-symbol strict replay smoke

Command used the 1-minute dataset, 100 candles per symbol, exact source `bitget_linear`, observed ToB required, 10-second quote max age, and L2 depth-sweep required. Output:
`runtime/state/futures_l2_multisymbol_strict_smoke.json`.

| Symbol | Trades | Diagnostic net PnL | ToB status | Observed / missing ToB quotes | L2 status | Observed / missing L2 quotes |
|---|---:|---:|---|---:|---|---:|
| BTCUSDT | 6 | +1.079164 | INSUFFICIENT_DATA | 6 / 4 | INSUFFICIENT_L2_DATA | 6 / 5 |
| ETHUSDT | 4 | -0.921407 | INSUFFICIENT_DATA | 1 / 4 | INSUFFICIENT_L2_DATA | 1 / 7 |
| SOLUSDT | 6 | -0.217168 | INSUFFICIENT_DATA | 5 / 4 | INSUFFICIENT_L2_DATA | 5 / 7 |
| XRPUSDT | 5 | +1.041944 | INSUFFICIENT_DATA | 1 / 9 | INSUFFICIENT_L2_DATA | 1 / 9 |
| DOGEUSDT | 7 | -0.829957 | INSUFFICIENT_DATA | 1 / 12 | INSUFFICIENT_L2_DATA | 1 / 12 |

All five symbols correctly report `strategy_promotion_eligible=False`; report-level `execution_cost_coverage_only=True`, `dry_run=True`, and `live_trading_enabled=False`. The PnL values are diagnostic outputs only and must not be interpreted as cost-complete results because ToB/L2 coverage is insufficient.

## Validation

- Targeted suite including the new audit tests: **43 passed**.
- Python compile check: passed.
- `git diff --check`: passed.
- Dashboard process remains active (PID 3191). Unauthenticated HTTP probe returned 401, which is the expected Basic Auth boundary; no credentials were exposed.
- No commit or push was performed. Existing local changes were preserved.

## Next gate

Keep the five-symbol collector running. Do not start a promotion-grade multi-symbol replay until:
1. Each symbol has >= 1 hour of observations;
2. Every symbol has no >30-second gap in the required replay window;
3. ToB and L2 quote coverage is complete for every simulated entry and exit;
4. The resulting replay includes fees, funding, spread, depth-swept impact, and chronological OOS separation.

Even after these conditions, REST snapshots remain an execution-cost approximation, not sequence-continuous L2. A separate websocket delta collector with sequence validation is needed before claiming full order-book continuity.
