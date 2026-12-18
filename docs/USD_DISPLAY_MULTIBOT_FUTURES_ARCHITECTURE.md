# Atlas Trading AI — USD Display & Multi-Bot Futures Architecture

## Currency display layer
- Convert Rial-denominated public market prices and turnover to USD-equivalent for dashboard readability.
- Conversion source: Ramzinex public `USDT/IRR` spot, cached 60 seconds. USDT is a proxy for USD, not an exact USD/IRR rate; displayed values must say `USD-equiv.`.
- Preserve native quote amount, quote currency, FX source, and timestamp. When FX is unavailable/stale/invalid, show `N/A` for conversion and retain native amount.
- Conversion is display-only. Never pass the converted price into position sizing, margin, fees, PnL, liquidation, stop-distance, or risk checks.
- Do not silently convert Toman and Rial. Toman must be multiplied by 10 before IRR-based conversion.

## Target architecture (Futures / Ramzinex)

`Market Data + Signal Core -> Quality Gate -> Central Router -> Bot Profiles -> Bot Risk Gates -> Paper/Shadow Ledger -> Central Monitoring`

- Central core owns market snapshots, timestamp quality, signal validity, regime/consensus, and global kill-switch.
- Independent bots are profile-driven; each has symbol/timeframe allowlists, strategy identity, confidence threshold, direction permissions, and a dedicated risk budget in a future risk manager.
- A signal is delivered only to eligible bots; stale, HOLD, unapproved, duplicate, out-of-scope, or low-confidence signals are blocked/skipped.
- Each bot needs its own ledger and exposure accounting, plus a central portfolio exposure/risk view to prevent correlated bots from exceeding aggregate limits.
- Exchange adapter (Ramzinex Futures) must be a separate module implementing only verified capabilities. No order API implementation is enabled until futures product endpoints, contract metadata, min size/step, margin mode, funding, mark/index price, and liquidation semantics are independently verified.

## Staged rollout (no autonomous live execution)
1. Read-only data capability discovery; verify futures instruments and endpoints.
2. Signal routing unit tests and offline historical replay; avoid lookahead.
3. Paper bots with separate ledgers; fees, slippage, funding, latency and partial-fill simulation.
4. Shadow mode: compute hypothetical orders without sending them.
5. Manual review and explicit per-order confirmation in any later live phase; DRY_RUN remains true and live execution disabled until separately authorized and safety review.

## Reliability thresholds
- No profitability claim until adequate, time-separated, walk-forward and cross-market OOS samples pass pre-registered metrics.
- Current router is a testable research/paper scaffold. It is not a trading bot, broker connector, or proof of edge.

## Bot Registry hardening (2026-11-29)

- `atlas/agents/bot_registry.py` provides validated JSON profile loading and atomic writes.
- Duplicate bot IDs and unknown profile keys are rejected; profiles are disabled by default unless explicit configuration opts in.
- Registry enable/disable requires a real boolean; no implicit truthiness.
- Router dedup storage is bounded with LRU-like oldest-entry eviction to prevent unbounded memory growth.
- Router remains paper-signal-only. Dedup eviction means very old signal IDs may become eligible again; downstream paper ledger must also enforce idempotency before treating any signal as a trade.

## Central multi-bot risk aggregation

`atlas/trading/multi_bot_risk.py` provides a pure aggregation gate for research/paper allocations:
- total gross notional across all bots;
- signed net directional exposure;
- total stop-loss risk (notional × stop-distance percent);
- per-bot and per-symbol concentration;
- declared bot risk budget validation.

This is an independent risk calculator and is not yet wired into paper execution. Caller must provide consistent quote currency and correct stop-distance inputs. It does not estimate liquidation risk, fees, slippage, funding, or correlation; those are separate gates and must not be assumed covered.
