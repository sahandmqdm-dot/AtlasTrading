from types import SimpleNamespace

import pytest

from atlas.backtesting.validation import _monte_carlo, validate_strategy
from tests.test_trading_system import candles


def test_validation_rejects_short_history_as_incomplete():
    report = validate_strategy(
        candles("up", 180), train_size=80, test_size=40, monte_carlo_runs=100, min_trades=50
    )
    assert report.status == "RESEARCH"
    assert report.total_windows == 2
    assert report.validation_score <= 100
    assert report.reasons
    assert len(report.parameter_stability) == 9


def test_monte_carlo_uses_fixed_notional_additive_equity():
    trades = [
        SimpleNamespace(net_pnl=10.0, entry_price=100.0, quantity=1.0),
        SimpleNamespace(net_pnl=10.0, entry_price=100.0, quantity=1.0),
    ]
    median_return, loss_probability, _ = _monte_carlo(trades, runs=1, seed=1, starting_equity=100.0)
    assert median_return == pytest.approx(20.0)
    assert loss_probability == 0.0


def test_monte_carlo_rejects_invalid_simulation_parameters():
    with pytest.raises(ValueError, match="runs"):
        _monte_carlo([], runs=0)
    with pytest.raises(ValueError, match="starting_equity"):
        _monte_carlo([], starting_equity=0)


def test_monte_carlo_is_seed_reproducible():
    trades = validate_strategy(
        candles("up", 180), train_size=80, test_size=40, monte_carlo_runs=50, min_trades=0
    ).walk_forward.trades
    assert _monte_carlo(trades, runs=100, seed=7) == _monte_carlo(trades, runs=100, seed=7)
