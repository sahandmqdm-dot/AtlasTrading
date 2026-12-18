from types import SimpleNamespace

import pytest

from atlas.backtesting.engine import calculate_max_drawdown


def test_drawdown_uses_fixed_virtual_equity_baseline_and_cumulative_path():
    trades = [
        SimpleNamespace(net_pnl=-10.0),
        SimpleNamespace(net_pnl=20.0),
        SimpleNamespace(net_pnl=-20.0),
    ]
    assert calculate_max_drawdown(trades, 100.0) == pytest.approx(18.1818181818)


def test_drawdown_rejects_invalid_baseline():
    with pytest.raises(ValueError):
        calculate_max_drawdown([], 0)
