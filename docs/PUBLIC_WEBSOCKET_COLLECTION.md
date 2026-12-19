# Public WebSocket Collection

## Scope

This increment adds strict, read-only public WebSocket parsing for:

- Bybit V5 linear public trades and order-book messages.
- Bitget V3 USDT-futures public trades.

`PublicTradeWebSocketCollector` subscribes only to public trade data, persists normalized observations through the existing append-only `TradeJournal`, and reports connection/reconnect/quality counters. It has no credentials, private channel, order-entry endpoint, or order-submission method.

## Runtime behavior

- Uses the `websockets` asyncio client with transport ping/pong plus exchange application heartbeats.
- Reconnects after transport or protocol failures using bounded exponential backoff and jitter.
- A receive-idle deadline marks the stream disconnected; it is not silently treated as a healthy connection.
- A stop request cancels a pending receive and interrupts reconnect backoff promptly; pending tasks are awaited/cancelled cleanly.
- Subscription acknowledgements and unrelated Bybit order-book messages are not misclassified as trade events.
- Exchange trade IDs and exchange event timestamps are retained. Receipt time is never substituted for missing exchange time.
- Each normalized trade keeps its raw row and SHA-256 hash in the append-only journal.
- Sequence is left unset for these public trade channels unless the provider contract documents a contiguous sequence. The collector does not invent continuity.
- Raw messages that fail the journal's PIT audit are still retained, but `pit_eligible` remains false.

## Important boundaries

1. Bybit order-book messages have a strict parser and typed representation, but this increment does **not** yet connect them to the durable order-book journal or the in-memory reconstructor.
2. Bybit's `u` update ID and `seq` cross sequence are preserved separately. The parser does not fabricate a `previous_sequence` pointer.
3. Bitget order-book WebSocket parsing, OKX WebSocket transport, and Nobitex WebSocket transport are not included in this increment.
4. Trade and order-book audit outcomes are not yet wired into the central Atlas PIT Gate, Consensus, or Risk Engine. This collector is an ingestion component, not a trading authorization.
5. The 12-second Bybit live smoke test is a connectivity/ingestion check only; it is not a soak test, loss-recovery certification, or proof of exchange-wide completeness.

## Live smoke evidence (2026-12-19)

Read-only mainnet public streams were exercised with temporary SQLite journals:

- Bybit BTCUSDT linear: 12 seconds, 1 connection, 63 trade messages, 188 trade observations inserted, 0 blocked batches, 0 reconnects.
- Bitget BTCUSDT USDT-futures: 10 seconds, 1 connection, 116 trade messages, 216 trade observations inserted, 0 blocked batches, 0 reconnects.

These short checks validate protocol compatibility and basic ingestion only. They do not prove zero packet loss over long sessions, full historical completeness, order-book synchronization, or PIT Gate integration.

## Tests

```powershell
python -m pytest -q tests/test_public_websocket_protocols.py
python -m ruff check atlas/market_data/public_websocket_protocols.py atlas/research/public_websocket_collection.py tests/test_public_websocket_protocols.py
```

## Official protocol references

- Bybit V5 public linear endpoint and connection: https://bybit-exchange.github.io/docs/v5/ws/connect
- Bybit public trades: https://bybit-exchange.github.io/docs/v5/websocket/public/trade
- Bybit order book: https://bybit-exchange.github.io/docs/v5/websocket/public/orderbook
- Bitget public trades: https://www.bitget.com/legacy-docs/uta/websocket/public/New-Trades-Channel
- Bitget V3 public WebSocket quick start: https://www.bitget.com/docs/uta/quick-start
