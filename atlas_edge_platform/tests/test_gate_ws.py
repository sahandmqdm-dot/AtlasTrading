import pytest

from atlas_edge.adapters.gate_ws import (
    GateOrderBookState,
    GateSequenceGap,
)
from atlas_edge.adapters.gate import GateMarketDataError


def snapshot():
    return {
        "id": 100,
        "current": 1700000000,
        "update": 1700000000,
        "bids": [{"p": "100", "s": "2"}, {"p": "99", "s": "3"}],
        "asks": [{"p": "101", "s": "4"}, {"p": "102", "s": "5"}],
    }


def test_rest_snapshot_initializes_sequence_and_market_type():
    state = GateOrderBookState("BTCUSDT", depth=20)
    result = state.load_rest_snapshot(snapshot())
    assert result["market_type"] == "PERPETUAL"
    assert result["sequence"] == "100"
    assert result["exchange_ts_ms"] == 1700000000000


def test_incremental_update_requires_contiguous_sequence_and_applies_absolute_sizes():
    state = GateOrderBookState("BTC_USDT", depth=20)
    state.load_rest_snapshot(snapshot())
    result = state.apply_update({
        "s": "BTC_USDT", "U": 101, "u": 103, "t": 1700000000100,
        "b": [{"p": "100", "s": "0"}, {"p": "98", "s": "7"}],
        "a": [{"p": "101", "s": "6"}],
    })
    assert result["sequence"] == "103"
    assert ["100", "2"] not in result["bids"]
    assert ["98", "7"] in result["bids"]
    assert ["101", "6"] in result["asks"]


def test_duplicate_old_update_is_ignored():
    state = GateOrderBookState("BTC_USDT", depth=20)
    state.load_rest_snapshot(snapshot())
    assert state.apply_update({
        "s": "BTC_USDT", "U": 90, "u": 100, "t": 1700000000100,
        "b": [], "a": [],
    }) is None


def test_sequence_gap_invalidates_book_and_forces_resnapshot():
    state = GateOrderBookState("BTC_USDT", depth=20)
    state.load_rest_snapshot(snapshot())
    with pytest.raises(GateSequenceGap):
        state.apply_update({
            "s": "BTC_USDT", "U": 102, "u": 103, "t": 1700000000100,
            "b": [], "a": [],
        })
    assert state.valid is False
    with pytest.raises(Exception, match="orderbook_not_valid"):
        state.as_payload("test")


def test_invalid_or_crossed_rest_snapshot_rejected():
    state = GateOrderBookState("BTC_USDT", depth=20)
    bad = snapshot()
    bad["asks"] = [{"p": "99", "s": "1"}]
    with pytest.raises(GateMarketDataError, match="crossed_gate_snapshot"):
        state.load_rest_snapshot(bad)


def test_full_websocket_snapshot_resets_local_state():
    state = GateOrderBookState("BTC_USDT", depth=20)
    state.load_rest_snapshot(snapshot())
    result = state.apply_update({
        "s": "BTC_USDT", "U": 200, "u": 205, "t": 1700000000200,
        "full": True,
        "b": [{"p": "110", "s": "1"}],
        "a": [{"p": "111", "s": "2"}],
    })
    assert result["sequence"] == "205"
    assert result["bids"] == [["110", "1"]]
    assert result["asks"] == [["111", "2"]]