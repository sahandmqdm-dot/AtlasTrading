import asyncio
import time

from atlas_edge.adapters.gate_ws import GateOrderBookState
from atlas_edge.domain import EventKind, MarketEvent
from atlas_edge.storage import EventStore
from atlas_edge.gate_collector import GateBookEventSink


def valid_book():
    state = GateOrderBookState("BTC_USDT", 20)
    return state.load_rest_snapshot({
        "id": 500, "current": time.time(), "update": time.time(),
        "bids": [{"p":"100","s":"2"}],
        "asks": [{"p":"101","s":"3"}],
    })


def test_gate_book_sink_persists_sequence_validated_event(tmp_path):
    store = EventStore(tmp_path / "edge.sqlite3")
    sink = GateBookEventSink(store)
    result = asyncio.run(sink(valid_book()))
    assert result["accepted"] is True
    assert sink.stats.received == 1
    assert sink.stats.accepted == 1
    with store.connect() as conn:
        row = conn.execute(
            "SELECT venue,symbol,market_type,kind,sequence,snapshot_id FROM market_events"
        ).fetchone()
    assert tuple(row) == ("gate","BTC_USDT","PERPETUAL","ORDERBOOK","500","500")


def test_gate_sink_rejects_missing_sequence_validation(tmp_path):
    store = EventStore(tmp_path / "edge.sqlite3")
    sink = GateBookEventSink(store)
    book = valid_book()
    book["sequence_valid"] = False
    try:
        asyncio.run(sink(book))
    except ValueError as exc:
        assert "sequence_invariant" in str(exc)
    else:
        raise AssertionError("invalid sequence state was accepted")
    assert sink.stats.received == 1
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 0


def test_gate_sink_rejects_stale_event_and_records_quality_issue(tmp_path):
    store = EventStore(tmp_path / "edge.sqlite3")
    sink = GateBookEventSink(store, max_age_ms=100)
    book = valid_book()
    book["exchange_ts_ms"] = 1
    result = asyncio.run(sink(book))
    assert result["accepted"] is False
    assert "STALE_EVENT" in result["reasons"]
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM quality_issues").fetchone()[0] == 1




def test_gate_multi_symbol_runner_persists_events(tmp_path, monkeypatch):
    from atlas_edge import gate_collector

    class FakeMultiSession:
        def __init__(self, symbols, on_book, **kwargs):
            self.symbols = tuple(symbols)
            self.on_book = on_book
            self.gap_count = 0
            self.resnapshot_count = 0
            self.message_count = 2

        async def run_forever(self, stop):
            await self.on_book(valid_book())
            stop.set()

    monkeypatch.setattr(
        gate_collector, "GateMultiSymbolSession", FakeMultiSession
    )
    store_path = tmp_path / "multi.sqlite3"
    result = asyncio.run(gate_collector.run_gate_multi_symbols(
        ["BTC_USDT", "ETH_USDT"], store_path, asyncio.Event()
    ))
    assert result["symbols"] == ["BTC_USDT", "ETH_USDT"]
    assert result["stats"]["accepted"] == 1
    assert result["database_integrity"] == "ok"
    assert result["trading_enabled"] is False
    with EventStore(store_path).connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM market_events"
        ).fetchone()[0] == 1


def test_gate_sharded_runner_staggers_small_connections(tmp_path, monkeypatch):
    from atlas_edge import gate_collector
    class FakeMultiSession:
        def __init__(self, symbols, on_book, **kwargs):
            self.symbols = tuple(symbols)
            self.gap_count = 0
            self.resnapshot_count = 0
            self.message_count = 0
        async def run_forever(self, stop):
            await asyncio.sleep(0)
            stop.set()
    monkeypatch.setattr(gate_collector, "GateMultiSymbolSession", FakeMultiSession)
    symbols = [f"COIN{i}_USDT" for i in range(21)]
    result = asyncio.run(gate_collector.run_gate_sharded_symbols(
        symbols, tmp_path / "sharded.sqlite3", asyncio.Event(),
        shard_size=10, startup_stagger_seconds=0,
    ))
    assert result["shard_count"] == 3
    assert result["symbols_requested"] == 21
    assert [len(shard["symbols"]) for shard in result["shards"]] == [10, 10, 1]
    assert result["database_integrity"] == "ok"
    assert result["trading_enabled"] is False


def test_gate_sharded_runner_stop_interrupts_pending_stagger(tmp_path, monkeypatch):
    from atlas_edge import gate_collector

    class FakeMultiSession:
        calls = 0
        def __init__(self, symbols, on_book, **kwargs):
            self.symbols = tuple(symbols)
            self.gap_count = 0
            self.resnapshot_count = 0
            self.message_count = 0
        async def run_forever(self, stop):
            FakeMultiSession.calls += 1
            stop.set()

    monkeypatch.setattr(
        gate_collector, "GateMultiSymbolSession", FakeMultiSession
    )
    started = __import__("time").monotonic()
    result = asyncio.run(gate_collector.run_gate_sharded_symbols(
        [f"COIN{i}_USDT" for i in range(31)],
        tmp_path / "stop-stagger.sqlite3",
        asyncio.Event(),
        shard_size=10,
        startup_stagger_seconds=5.0,
    ))
    elapsed = __import__("time").monotonic() - started
    assert result["shard_count"] == 4
    assert FakeMultiSession.calls == 1
    assert elapsed < 1.0
    assert result["database_integrity"] == "ok"