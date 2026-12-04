# Forward Execution Data Protocol

Status: ACTIVE COLLECTION / NOT YET QUALIFIED
Provider: Bitget public USDT-futures order book
Symbols: BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, DOGEUSDT
Database: runtime/state/research_90d_clean.sqlite3

## Collection contract
- Capture exchange-timestamped top-of-book observations; no historical reconstruction, interpolation, or fabricated quotes.
- Default target cadence: one observation per symbol about every 30 seconds.
- One collector process per project/database, enforced with an OS file lock.
- Each cycle is appended to runtime/logs/execution-cost-collector.log as JSONL.
- runtime/state/execution_costs/collector_state.json is an atomic heartbeat with cycle, PID, success/failure counts and timestamps.
- Ten consecutive cycles where all symbols fail causes a controlled collector exit. Per-symbol failures do not prevent other symbols from being recorded.
- Source must remain Bitget; conflicting duplicate timestamps are rejected by the SQLite store.

## Data-quality gates
The quality CLI scopes its checks to the current collector run epoch, so an old outage from a previous run does not permanently poison a new forward sample.
- Minimum uninterrupted collection duration: 168 hours (7 days) for preliminary spread-OOS eligibility.
- Observation density: at least 80% of expected observations based on the configured cadence.
- Maximum gap: 600 seconds.
- Latest observation age: at most 120 seconds.
- All rows must be Bitget and duplicate timestamps must be absent.
- The 7-day gate is a technical collection minimum, not proof of statistical representativeness or strategy edge.

Run:
    cd ~/AtlasTradingAI
    ATLAS_RESEARCH_DB=runtime/state/research_90d_clean.sqlite3 python scripts/android/orderbook_quality.py

Exit code 0 means the configured data-quality gates passed; exit code 2 means collection is still incomplete or failed a gate.

## Forward holdout rules
- Freeze signal definitions, UTC Session VWAP anchor, regime classifier, symbol universe, fee assumptions and slippage assumptions before scoring the forward period.
- Do not tune thresholds against this forward sample and then report the same sample as validation.
- Spread cost may be modeled only when both entry and exit have sufficiently fresh snapshots under the backtest's age limit. Otherwise mark that trade/sample as unavailable; never substitute current spread for historical spread.
- Report per-symbol and pooled metrics, sample counts, coverage, funding events, spread coverage, and uncertainty intervals.
- Regime buckets below 20 trades remain descriptive only. Even above 20, regime findings are exploratory until confirmed on a later untouched period.
- No strategy promotion, agent-weight updates, or live execution based on this collection gate.

Safety: DRY_RUN=True; LIVE_TRADING_ENABLED=False; order execution routes remain disabled.
