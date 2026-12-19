# Public WebSocket Collection

## Read-only trade streams

The public trade collector supports:

- Bybit V5 linear public trades.
- Bitget V3 USDT-futures public trades.

`PublicTradeWebSocketCollector` uses the `websockets` asyncio client, application/transport heartbeat, bounded exponential reconnect with jitter, prompt cancellation, and append-only `TradeJournal` persistence. It has no credentials, private channel, order-entry endpoint, or order-submission method.

## Bybit linear order-book stream

`BybitOrderBookWebSocketCollector` subscribes only to `orderbook.{depth}.{symbol}` (default depth 50) and performs the complete in-process path:

1. Wait for the exchange's initial `snapshot`; no delta is applied before it.
2. Validate exchange event time, receive/process timestamps, positive Decimal levels, sorted sides, non-crossed book and freshness.
3. Install the snapshot in `OrderBookReconstructor` and persist it to `OrderBookJournal`.
4. Apply deltas using the documented Bybit `u` update ID, requiring the next value to equal the last accepted update ID + 1.
5. Apply zero-size level deletions and insert/update non-zero sizes using Decimal arithmetic.
6. On a gap, crossed book, stale event, `u=1` reset signal, unexpected payload, transport failure or reconnect, block consumption and require a fresh snapshot.
7. On graceful stop, persist a `STREAM_RESET` boundary and make the last in-memory book unavailable to future consumers.

Bybit's `seq` is preserved as a cross-sequence only. It is not required to be consecutive and is never used as a per-stream previous pointer. The raw delta journal rows keep `previous_sequence=NULL`; no provider `pu` field is fabricated.

## Operational command

Run from the AtlasTrading module root:

```powershell
$env:ATLAS_ORDER_BOOK_DB = "runtime/order_book.sqlite3"
python scripts/collect_bybit_orderbook.py --symbol BTCUSDT --depth 50 --duration-seconds 60
```

Omit `--duration-seconds` or set it to `0` to run until Ctrl+C. The shared API reads the same database path from `ATLAS_ORDER_BOOK_DB`; otherwise it uses `{data_dir}/order_book.sqlite3`. Keep the collector and API on the same path.

## Central read-only PIT gate

`GET /api/v1/market-data/order-book/pit-gate?source=bybit&symbol=BTCUSDT` combines:

- Central Clock Authority `PASS_FOR_LOCAL_TIMESTAMPING` status.
- Synchronized order-book sequence state.
- Freshness of the latest accepted snapshot/delta.
- SHA-256 verification of every raw event since the latest connection boundary.
- Independent replay of raw Bybit `u` values, checking that stored sequence metadata matches the payload and that accepted deltas are consecutive.
- Persisted stream-reset / sequence-gap state.

HTTP 200 means order-book PIT eligibility only. HTTP 503 means blocked. This endpoint does not authorize strategy execution, risk, account access, or order submission. It is a provider-specific evidence gate, not a global switch for every strategy: strategies that do not require order-book evidence must not be blocked by its absence.

## Live smoke evidence (2026-12-19)

Read-only Bybit BTCUSDT linear depth-50 stream, using a temporary SQLite journal:

- Duration: 8 seconds.
- Connections: 1; reconnects: 0.
- Messages: 220 (1 snapshot + 219 deltas).
- Accepted updates: 220; rejected updates: 0.
- Final state after deliberate collector stop: `WAITING_FOR_SNAPSHOT`.
- Journal events: 222 (connection reset + snapshot + 219 deltas + stop reset).

This validates short-session protocol compatibility, reconstruction, persistence and safe shutdown. It is not a long-duration packet-loss certification or a proof of complete market depth.

## Known boundaries

1. Bybit level-50 order book is wired end-to-end to its journal and in-memory reconstructor. The reconstructed book is currently process-local; a restarted process deliberately requires a new exchange snapshot rather than replaying a journal into a trading consumer.
2. `analyze_candles` now accepts `required_evidence=("order_book",)` plus the PIT-gate payload. A failed/missing/mismatched gate adds a hard `order_book_quality` veto to the orchestrator and final adjudicator, sets `risk_ok=False`, and suppresses directional signals and scenario plans. Strategies that do not declare this requirement are not globally blocked. The calling strategy must explicitly declare the requirement; no blanket default has been imposed.
3. The separate downstream FuturesRiskEngine/execution integration is not certified by this gate. No order authorization is granted.
4. Bitget order-book, OKX WebSocket, and Nobitex WebSocket order-book clients remain unimplemented.
5. Bybit's stream provides the subscribed depth only. Levels outside that depth are unknown and must not be represented as full-depth liquidity.
6. The collector stores public market data only. It never uses credentials or sends orders.

## Tests

```powershell
python -m pytest -q tests/test_order_book_gate.py tests/test_order_book_journal.py tests/test_order_book_reconstruction.py tests/test_public_websocket_protocols.py
python -m ruff check atlas/market_data/order_book_gate.py atlas/market_data/order_book_journal.py atlas/market_data/order_book_reconstruction.py atlas/market_data/public_websocket_protocols.py atlas/research/public_websocket_collection.py scripts/collect_bybit_orderbook.py
```

## Official protocol references

- Bybit V5 public linear endpoint: https://bybit-exchange.github.io/docs/v5/ws/connect
- Bybit public trades: https://bybit-exchange.github.io/docs/v5/websocket/public/trade
- Bybit level-1/50/200/1000 order book: https://bybit-exchange.github.io/docs/v5/websocket/public/orderbook
- Bybit official order-book update-ID continuity guidance: https://bybit-exchange.github.io/docs/zh-TW/v5/websocket/public/orderbook
- Bybit full-depth REST-snapshot + delta synchronization: https://bybit-exchange.github.io/docs/v5/websocket/public/full-ob
- Bitget public trades: https://www.bitget.com/legacy-docs/uta/websocket/public/New-Trades-Channel
- Bitget V3 public WebSocket quick start: https://www.bitget.com/docs/uta/quick-start
