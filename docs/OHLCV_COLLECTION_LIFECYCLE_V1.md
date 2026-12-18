# OHLCV Collection Lifecycle v1

## Separation of responsibilities

Atlas now has two independent collection operations:

- `HISTORICAL_BACKFILL`: bounded, backward-paginated acquisition for an explicit UTC start/end range. The checkpoint is stored in `collector_state.sqlite3`; process restarts resume from the last committed page.
- `LIVE_INCREMENTAL`: repeatedly fetches the newest closed candles and appends only unseen bars. It does not depend on the backfill completion flag and can run before, during, or after historical backfill.

Both write to the dedicated `collector_ohlcv.sqlite3` dataset. This isolates the new single-source Bybit collector from legacy datasets that may contain multiple provider lineages.

## Commands

Example: backfill 7 days of 1m BTCUSDT candles (run repeatedly to resume):

```powershell
.\.venv\Scripts\python.exe scripts\collect_ohlcv.py --mode backfill --symbol BTCUSDT --timeframe 1m --start 2026-12-07T00:00:00Z --end 2026-12-14T00:00:00Z --max-pages 10
```

Continuous live collection (Ctrl+C to stop):

```powershell
.\.venv\Scripts\python.exe scripts\collect_ohlcv.py --mode live --provider okx --symbol BTCUSDT --timeframe 1m --interval-seconds 30
```

Multiple symbols/timeframes are supplied by repeating `--symbol` and `--timeframe`. The provider can be selected with `--provider okx` (default) or `--provider bybit`.

## Integrity and recovery

- Only timezone-aware UTC boundaries aligned to timeframe intervals are accepted.
- Incomplete exchange candles are excluded.
- Backfill checkpoints advance only after successful page persistence.
- Same timestamp with different OHLCV/source lineage is a conflict, not silently overwritten.
- When historical pagination reaches the start boundary, the collector re-queries exact missing intervals across the entire requested range (bounded by the page budget). The live cycle independently scans the recent stored window and re-queries recent missing intervals.
- Gaps that cannot be recovered remain explicit; no synthetic candle is inserted.
- Coverage percentage is calculated against the explicitly requested range, not an inferred or moving denominator. Reaching the start cursor with unresolved holes is reported as `COMPLETED_WITH_GAPS`, never `COMPLETED`.
- A partial page, provider outage, listing-history boundary, or unresolved gap does not become 100% coverage.

## Known limitations

- This v1 collector defaults to OKX public linear market data (Bybit can be selected explicitly) and keeps one provider lineage per dataset. It does not claim Ramzinex/Nobitex execution-price equivalence.
- Backfill pagination is bounded by the provider's 1000-candle page cap. Each invocation has a configurable page budget; rerun to resume.
- Live collection is a separately supervised CLI process, not silently launched by the Streamlit dashboard.
- This module is research ingestion only. It has no account endpoints, private credentials, or order-submission capability.

## Timestamp, pagination and PIT semantics

- Exchange OHLCV timestamps represent the **candle opening time**. A bar is eligible only after `open_time + timeframe_duration <= now`; freshness is measured from that close time, not from the opening timestamp.
- Only exchange-confirmed/closed candles are persisted. The collector does not synthesize missing bars. Coverage is computed against the exact expected timestamp grid for the requested inclusive range.
- OKX recent candles use `/api/v5/market/candles`. Requests whose cursor is older than the recent 24-hour window switch to `/api/v5/market/history-candles` (maximum 100 rows per historical page). The cursor is persisted so interrupted backfills can resume.
- Historical backfill is an OHLCV archive for research/backtesting. It is **not point-in-time (PIT) evidence**: downloading a candle today does not prove that the candle was available to the system at its original market time.
- Current `OHLCVDatasetStore` persists source and quote-unit classification, but does not yet persist per-row `source_event_id`, original receive timestamp, timestamp precision, or raw payload hash. Therefore this dataset must not be used as a forensic/PIT replay source until that provenance layer is added.
- The independent Bitget/Gate reference-feed coverage gate remains separate. Historical OHLCV backfill must never be used to fill or certify missing PIT observations.
