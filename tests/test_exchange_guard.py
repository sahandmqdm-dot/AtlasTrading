import pytest

from core.exchange import DRY_RUN, LIVE_TRADING_ENABLED, place_order


def test_live_execution_defaults_are_locked():
    assert DRY_RUN is True
    assert LIVE_TRADING_ENABLED is False


def test_order_placement_is_not_implemented():
    with pytest.raises(RuntimeError, match="disabled"):
        place_order("BTC-USDT-SWAP", "buy", 1)
