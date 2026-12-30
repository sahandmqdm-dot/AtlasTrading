import pytest

from atlas_edge.gate_multi_ws import GateMultiSymbolSession


async def _sink(_book):
    return None


def test_gate_multi_symbol_maintains_independent_book_states():
    session = GateMultiSymbolSession(["BTC_USDT", "ETH_USDT"], _sink)
    assert session.symbols == ("BTC_USDT", "ETH_USDT")
    assert set(session.states) == {"BTC_USDT", "ETH_USDT"}
    assert session.states["BTC_USDT"] is not session.states["ETH_USDT"]
    assert session.states["BTC_USDT"].last_update_id is None
    assert session.states["ETH_USDT"].last_update_id is None


def test_gate_multi_symbol_rejects_duplicate_contracts():
    with pytest.raises(ValueError, match="duplicate_gate_symbols"):
        GateMultiSymbolSession(["BTC_USDT", "BTC_USDT"], _sink)


def test_gate_multi_symbol_enforces_connection_chunk_limit():
    with pytest.raises(ValueError, match="gate_connection_symbol_limit_exceeded"):
        GateMultiSymbolSession(
            ["BTC_USDT", "ETH_USDT", "SOL_USDT"],
            _sink,
            max_symbols_per_connection=2,
        )


def test_gate_multi_symbol_rejects_invalid_20ms_depth():
    with pytest.raises(ValueError, match="gate_20ms_requires_depth_20"):
        GateMultiSymbolSession(["BTC_USDT"], _sink, depth=50, frequency="20ms")