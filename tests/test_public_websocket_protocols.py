import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from atlas.market_data.public_websocket_protocols import (
    BitgetUsdtFuturesWebSocketProtocol,
    BybitLinearWebSocketProtocol,
    PublicWebSocketProtocolError,
)
from atlas.market_data.trade_journal import TradeJournal
from atlas.research.public_websocket_collection import PublicTradeWebSocketCollector


def _ms(offset_seconds: int = -1) -> str:
    return str(int((datetime.now(UTC) + timedelta(seconds=offset_seconds)).timestamp() * 1000))


def test_bybit_subscription_is_public_linear_only():
    request = BybitLinearWebSocketProtocol.subscriptions("BTCUSDT", orderbook_depth=50)
    assert request == {
        "op": "subscribe",
        "args": ["publicTrade.BTCUSDT", "orderbook.50.BTCUSDT"],
    }
    with pytest.raises(ValueError):
        BybitLinearWebSocketProtocol.subscriptions("BTCUSDT", orderbook_depth=25)


def test_bybit_ws_trades_preserve_exchange_ids_time_and_raw_payload():
    message = {
        "topic": "publicTrade.BTCUSDT",
        "type": "snapshot",
        "ts": int(_ms()),
        "data": [
            {
                "T": _ms(),
                "s": "BTCUSDT",
                "S": "Buy",
                "v": "0.01",
                "p": "90000.5",
                "i": "native-trade-1",
                "seq": 12345,
            }
        ],
    }
    rows = BybitLinearWebSocketProtocol.parse_trades(message)
    assert len(rows) == 1
    assert rows[0].trade_id == "native-trade-1"
    assert rows[0].source_clock == "BYBIT_PUBLIC_TRADE_T"
    assert rows[0].sequence is None
    assert rows[0].raw_payload["seq"] == 12345


def test_bybit_ws_orderbook_snapshot_and_delta_are_typed_separately():
    base = {
        "topic": "orderbook.50.BTCUSDT",
        "ts": int(_ms()),
        "cts": int(_ms()),
        "data": {
            "s": "BTCUSDT",
            "b": [["100", "2"]],
            "a": [["101", "3"]],
            "u": 10,
            "seq": 50,
        },
    }
    snapshot = BybitLinearWebSocketProtocol.parse_orderbook({**base, "type": "snapshot"})
    delta = BybitLinearWebSocketProtocol.parse_orderbook({**base, "type": "delta"})
    assert snapshot.kind == "SNAPSHOT"
    assert delta.kind == "DELTA"
    assert snapshot.update_id == 10
    assert snapshot.cross_sequence == 50
    assert snapshot.bids == (("100", "2"),)
    assert len(snapshot.raw_payload_hash) == 64


def test_bybit_ws_rejects_malformed_trade_and_orderbook_payloads():
    with pytest.raises(PublicWebSocketProtocolError):
        BybitLinearWebSocketProtocol.parse_trades({"topic": "publicTrade.BTCUSDT", "data": [{}]})
    with pytest.raises(PublicWebSocketProtocolError):
        BybitLinearWebSocketProtocol.parse_orderbook(
            {
                "topic": "orderbook.50.BTCUSDT",
                "type": "delta",
                "ts": _ms(),
                "cts": int(_ms()),
                "data": {"s": "BTCUSDT", "b": [], "a": [], "u": "bad"},
            }
        )


def test_bitget_ws_trade_parser_does_not_invent_sequence():
    message = {
        "action": "update",
        "arg": {"instType": "usdt-futures", "topic": "publicTrade", "symbol": "BTCUSDT"},
        "data": [
            {
                "i": "bitget-native-id",
                "p": "90000",
                "v": "0.1",
                "S": "sell",
                "T": _ms(),
                "L": "link-id",
            }
        ],
    }
    rows = BitgetUsdtFuturesWebSocketProtocol.parse_trades(message)
    assert rows[0].trade_id == "bitget-native-id"
    assert rows[0].sequence is None
    assert rows[0].side == "sell"


def test_bitget_subscription_ack_is_not_mistaken_for_trade():
    assert BitgetUsdtFuturesWebSocketProtocol.parse_trades({"event": "subscribe"}) == ()


class _FakeSocket:
    def __init__(self, messages):
        self.messages = iter(messages)
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def send(self, value):
        self.sent.append(value)

    async def recv(self):
        try:
            return next(self.messages)
        except StopIteration as exc:
            raise ConnectionError("simulated disconnect") from exc


def test_collector_journals_public_trade_before_reconnect_limit(tmp_path):
    trade = {
        "topic": "publicTrade.BTCUSDT",
        "type": "snapshot",
        "ts": int(_ms()),
        "data": [
            {
                "T": _ms(),
                "s": "BTCUSDT",
                "S": "Buy",
                "v": "0.01",
                "p": "90000",
                "i": "collector-trade-1",
            }
        ],
    }
    socket = _FakeSocket([json.dumps(trade)])

    def connector(*_args, **_kwargs):
        return socket

    journal = TradeJournal(tmp_path / "ws-trades.sqlite")
    collector = PublicTradeWebSocketCollector(
        protocol=BybitLinearWebSocketProtocol(),
        journal=journal,
        connect=connector,
        reconnect_initial_seconds=0.001,
        reconnect_max_seconds=0.001,
        random_uniform=lambda low, high: 1.0,
    )
    result = asyncio.run(collector.run("BTCUSDT", stop_event=asyncio.Event(), max_reconnects=0))
    assert result["connections"] == 1
    assert result["messages"] == 1
    assert result["inserted"] == 1
    assert result["state"] == "RECONNECT_LIMIT_REACHED"
    assert journal.count() == 1
    assert json.loads(socket.sent[0])["op"] == "subscribe"


def test_collector_rejects_invalid_timeouts(tmp_path):
    with pytest.raises(ValueError):
        PublicTradeWebSocketCollector(
            protocol=BybitLinearWebSocketProtocol(),
            journal=TradeJournal(tmp_path / "invalid.sqlite"),
            heartbeat_seconds=30,
            receive_timeout_seconds=20,
        )


def test_bybit_trade_parser_ignores_orderbook_and_subscription_ack_messages():
    assert (
        BybitLinearWebSocketProtocol.parse_trades(
            {
                "topic": "orderbook.50.BTCUSDT",
                "type": "snapshot",
                "data": {"s": "BTCUSDT", "b": [], "a": [], "u": 1, "cts": int(_ms())},
            }
        )
        == ()
    )
    assert (
        BybitLinearWebSocketProtocol.parse_trades(
            {
                "op": "subscribe",
                "success": True,
            }
        )
        == ()
    )


def test_collector_stops_promptly_while_socket_is_idle(tmp_path):
    class IdleSocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def send(self, _value):
            return None

        async def recv(self):
            await asyncio.Future()

    stop = asyncio.Event()
    collector = PublicTradeWebSocketCollector(
        protocol=BybitLinearWebSocketProtocol(),
        journal=TradeJournal(tmp_path / "idle.sqlite"),
        connect=lambda *_args, **_kwargs: IdleSocket(),
        heartbeat_seconds=1,
        receive_timeout_seconds=3,
    )

    async def exercise():
        asyncio.get_running_loop().call_later(0.02, stop.set)
        return await collector.run("BTCUSDT", stop_event=stop, max_reconnects=0)

    result = asyncio.run(exercise())
    assert result["state"] == "STOPPED"
    assert result["connections"] == 1
    assert result["messages"] == 0


def test_bybit_orderbook_collector_reconstructs_and_journals_snapshot_delta(tmp_path):
    from atlas.market_data.order_book_journal import OrderBookJournal
    from atlas.research.public_websocket_collection import BybitOrderBookWebSocketCollector

    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    snapshot = {
        "topic": "orderbook.50.BTCUSDT",
        "type": "snapshot",
        "ts": now_ms,
        "cts": now_ms,
        "data": {
            "s": "BTCUSDT",
            "b": [["99", "2"]],
            "a": [["101", "3"]],
            "u": 100,
            "seq": 1000,
        },
    }
    delta = {
        "topic": "orderbook.50.BTCUSDT",
        "type": "delta",
        "ts": now_ms,
        "cts": now_ms,
        "data": {
            "s": "BTCUSDT",
            "b": [["99", "4"]],
            "a": [],
            "u": 101,
            "seq": 9000,
        },
    }
    socket = _FakeSocket([json.dumps(snapshot), json.dumps(delta)])

    journal = OrderBookJournal(tmp_path / "ws-book.sqlite")
    collector = BybitOrderBookWebSocketCollector(
        journal=journal,
        connect=lambda *_args, **_kwargs: socket,
        heartbeat_seconds=1,
        receive_timeout_seconds=3,
        reconnect_initial_seconds=0.001,
        reconnect_max_seconds=0.001,
    )
    stop = asyncio.Event()

    def stop_after_delta(state):
        if state["state"] == "BOOK_UPDATED" and state.get("deltas") == 1:
            stop.set()

    result = asyncio.run(
        collector.run(
            "BTCUSDT",
            stop_event=stop,
            max_reconnects=0,
            on_status=stop_after_delta,
        )
    )
    assert result["state"] == "STOPPED"
    assert result["snapshots"] == 1
    assert result["deltas"] == 1
    assert result["accepted_updates"] == 2
    rows = journal.read()
    assert [row["event_kind"] for row in rows] == [
        "STREAM_RESET",
        "SNAPSHOT",
        "BYBIT_DELTA",
        "STREAM_RESET",
    ]
    assert rows[2]["previous_sequence"] is None
    assert rows[2]["sequence"] == 101
    assert journal.sequence_state("bybit", "BTCUSDT").state == "WAITING_FOR_SNAPSHOT"
    assert journal.sequence_state("bybit", "BTCUSDT").last_sequence is None
    assert result["book_state"] == "WAITING_FOR_SNAPSHOT"
