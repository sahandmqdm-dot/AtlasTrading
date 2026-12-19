# Market Data Temporal Integrity

## Contract

`atlas.market_data.temporal_integrity` defines a provider-neutral audit contract for one ordered source/instrument/channel stream. Each observation carries separate:

- `event_time`: provider/exchange event timestamp; never substituted with local time.
- `received_at`: local receipt timestamp.
- `processed_at`: local processing timestamp.
- `timestamp_precision`, `source_timezone`, and `source_clock`.
- Optional source-native `event_id` and sequence number.

All timestamps must be timezone-aware. They are normalized to UTC for comparison without changing the original observation. The audit rejects stale/future-dated events, invalid clock ordering, duplicate event IDs, out-of-order events, and sequence regressions. Sequence gaps are reported as warnings by default and become blocking when `require_sequence=True`.

## Important boundaries

- Clock Authority PASS certifies local timestamping readiness only. It does not certify exchange clocks or event timestamps.
- A REST order-book snapshot has no continuous sequence guarantee; do not require diff-stream sequence numbers for it.
- Candle open time, trade event time, funding settlement time, and OI observation time are different timestamp semantics and must not be conflated.
- This audit does not sort, deduplicate, interpolate, forward-fill, or mutate records.
- Missing provenance must remain missing and block PIT certification; receipt time must never be copied into event time.

## OHLCV ingestion integration

- `OHLCV` now carries separate provider `received_at` and local `processed_at`, timestamp precision, timezone, source-clock identity, and explicit `CANDLE_OPEN_TIME` semantics.
- The Bybit and OKX adapters populate this provenance from their public kline/candle responses. The exchange timestamp remains the candle **open** time; it is not misrepresented as publication time.
- `audit_ohlcv_batch()` measures freshness from the expected candle close and intentionally does not calculate exchange-event-to-receipt latency for candle-open timestamps.
- `OHLCVCollectionService.live_once()` audits the newest closed candle. It still stores raw candles when provenance is missing or invalid, but returns `pit_eligible=false` so downstream PIT consumers can veto the observation.
- `OHLCVDatasetStore` writes acquisition metadata to append-only `candle_observations`, independently of the canonical candle table. Repeated polls do not overwrite earlier observation records; the table can be read through `get_observations()`.
- Historical backfill is deliberately not subjected to live freshness limits. A separate replay/as-of certification policy is still required before historical datasets can be declared PIT-clean.

## Current implementation status

The first live OHLCV boundary is integrated for Bybit and OKX. Bitget and Nobitex adapters, trade streams, order-book snapshots/diffs, funding, open interest, and APEX/ChartAnalyzer downstream gates are not yet certified by this integration. Missing provenance remains explicit rather than inferred.

## Verification

`python -m pytest -q tests/test_temporal_integrity.py tests/test_collection_service.py tests/test_ohlcv_store.py tests/test_bybit_market_data.py tests/test_okx_market_data.py` — 109 passed.

## Order-book snapshot integration

- Added `audit_order_book_snapshot()` for provider-neutral REST snapshots and sequenced diff events.
- It validates positive finite price/size levels, bid/ask ordering, crossed books, snapshot freshness, future skew, receipt/processing ordering, and optional spread metrics.
- REST snapshots do not require a sequence number. Diff streams require an explicit current and previous sequence and strict contiguity; a REST snapshot is never treated as a diff stream.
- Nobitex order-book responses now preserve `lastUpdate` as the source snapshot time, with separate receive/process timestamps, millisecond precision, source-clock identity, and raw response hash. Invalid or missing `lastUpdate` is rejected by this adapter.
- Bitget order-book responses now preserve receipt/process timestamps and raw response hash. If the response includes `ts`, it is retained as exchange snapshot time; if absent, the raw book remains observable but `source_timestamp_available=false`. This is a provenance-presence flag, not PIT certification; consumers must run the full order-book auditor before certification. Malformed supplied timestamps fail closed.
- This is not yet a durable order-book journal or a WebSocket diff reconstruction engine. Neither adapter is certified for sequence-continuous depth reconstruction by this work.

## Order-book verification

`python -m pytest -q tests/test_order_book_integrity.py tests/test_nobitex_market_data.py tests/test_bitget_market_data.py tests/test_temporal_integrity.py` — 40 passed.

## Full regression verification

- Full AtlasTrading suite after the OHLCV and order-book changes: `python -m pytest -q` — 953 passed.
- `compileall` for changed market-data/collector modules: passed.
- `git diff --check`: passed.
- No commit/push; changes remain local.


## Trade event contract

The provider-neutral trade contract is implemented in
`atlas/market_data/trade_integrity.py`. Each observation keeps source,
instrument, channel, stable source trade ID, exchange event time, local receive
and processing times, timestamp precision, source clock/timezone, Decimal-safe
price and quantity, side, and optional source sequence/raw-payload hash.

The audit is fail-closed: missing trade IDs, missing exchange event time,
unsupported timestamp precision, invalid price/quantity/side, duplicate IDs,
out-of-order events, stale/future events, and incomplete temporal provenance
block certification. Receive time is never substituted for exchange event time.

REST trade history does not require sequence continuity. A live stream requires
sequence only when the provider documents a contiguous sequence for that exact
channel. Trade IDs are not assumed to be contiguous sequence numbers.

**Integration boundary:** current AtlasTrading Bybit, OKX, Bitget and Nobitex
market-data adapters do not yet expose a common public-trades fetch method.
This module is a validation contract only; it does not claim adapter coverage,
durable journaling, WebSocket reconstruction, or automatic PIT Gate/Consensus
enforcement. Raw provider payloads should be retained by a future adapter or
journal before normalization, and any missing provenance must remain explicit.

Focused tests: `tests/test_trade_integrity.py`.


## Public trade REST adapters and durable journal

Read-only public trade collection is now available through
`fetch_public_trades(symbol, limit=...)` on Bybit, OKX, Bitget and Nobitex.
The adapters preserve exchange-native trade IDs where the provider documents
them, parse event timestamps as Unix milliseconds, preserve prices/quantities as
`Decimal`, retain each raw row and a SHA-256 row hash, and capture local receive
and processing times. REST responses are normalized to chronological order by
reversing the documented newest-first page; no synthetic sequence is inferred.

Provider limitations are explicit:
- Bybit: `execId` is the source trade ID; `seq` is not treated as a contiguous
  REST stream sequence.
- OKX: `tradeId` is the source trade ID; `ts` is exchange event time in ms.
- Bitget: `execId` is the fill execution ID; `ts` is exchange event time in ms.
  This adapter currently targets USDT futures public fills.
- Nobitex: the documented REST `/v2/trades/{symbol}` rows have no stable trade
  ID. The adapter retains the rows with `trade_id=None`; the PIT audit blocks
  them rather than manufacturing an identifier. A zero-volume row is retained
  but also fails the positive-quantity quality rule.

`TradeJournal` persists normalized fields, raw provider rows, hashes, audit
state and audit errors in SQLite WAL mode with FULL synchronous durability.
Exact-observation retries are idempotent; repeated native trade IDs at later
observations are retained and flagged rather than silently discarded.
`PublicTradeCollectionService.collect_once()` connects a provider to the
journal and returns an explicit PIT eligibility result. Blocked observations
are still retained for investigation and cannot be certified.

## Order-book journal and sequence recovery

`OrderBookJournal` retains raw REST snapshots and diff messages in an append-only
SQLite journal. REST snapshots are checked for sorted levels, crossed books,
exchange timestamp provenance and freshness before they can anchor a sequence.
The generic recovery tracker uses the provider's documented previous-sequence
pointer (`pu`, `prevSeqId`, `pseq`) and does not assume sequence numbers
increment by one. A gap or regression forces `RESNAPSHOT_REQUIRED`; subsequent
diffs remain blocked until a fresh valid snapshot is installed. Sequence state
is reconstructed from the durable journal after process restart.

**Integration boundary:** this is a durable sequence-validation and raw-event
journal, not yet a full in-memory order-book reconstruction engine. The current
providers' WebSocket subscription clients, provider-specific diff parsers,
snapshot/delta application, reconnect orchestration and exchange-level
resynchronization are not yet wired to this journal. Until that is completed,
`NOT_RECONSTRUCTED` is not a valid book for strategy, PIT, Consensus or Risk
consumption. This layer has no order-placement capability.


## Normalized order-book reconstruction

`OrderBookReconstructor` now applies normalized price/size deltas to a
snapshot-anchored in-memory book. It supports add/update/delete semantics
(`size=0` deletes a level), validates sequence previous-pointers, event-time
freshness, finite Decimal levels, non-empty sides and non-crossed best prices.
A malformed, stale, crossed or sequence-gapped update is rolled back and moves
the book to `RESNAPSHOT_REQUIRED`; `snapshot()` refuses access until a fresh
valid snapshot is installed.

This component consumes normalized deltas. It does not itself open exchange
WebSocket connections or infer provider-specific message fields. The Bybit,
OKX, Bitget and Nobitex WebSocket subscription/reconnect clients and their
provider-specific parsers remain a separate integration task. Until they are
wired to this reconstructor and journal, no live reconstructed order book is
advertised as available to strategy consumers.
