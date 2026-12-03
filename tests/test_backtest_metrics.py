import math

import pytest

from atlas.analysis.backtest_metrics import calculate_backtest_metrics


def test_compounded_equity_and_drawdown_are_calculated_from_net_returns():
    result = calculate_backtest_metrics(
        [0.10, -0.20, 0.10],
        initial_equity=1000,
        periods_per_year=12,
    )
    assert result.period_count == 3
    assert result.ending_equity == pytest.approx(968)
    assert result.total_return_pct == pytest.approx(-3.2)
    assert result.max_drawdown_pct == pytest.approx(20)
    assert result.win_rate == pytest.approx(2 / 3)
    assert result.profit_factor == pytest.approx(188 / 220)


def test_sharpe_and_sortino_use_period_annualization():
    result = calculate_backtest_metrics(
        [0.01, 0.02, -0.01, 0.03],
        initial_equity=1000,
        periods_per_year=252,
        risk_free_rate_per_period=0.001,
    )
    assert result.annualized_sharpe is not None
    assert result.annualized_sortino is not None
    assert math.isfinite(result.annualized_sharpe)
    assert math.isfinite(result.annualized_sortino)


def test_zero_volatility_or_no_downside_is_reported_as_unavailable():
    result = calculate_backtest_metrics(
        [0.01, 0.01, 0.01],
        initial_equity=1000,
        periods_per_year=365,
    )
    assert result.annualized_sharpe is None
    assert result.annualized_sortino is None
    assert result.profit_factor is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"initial_equity": 0, "periods_per_year": 252},
        {"initial_equity": 1000, "periods_per_year": 0},
        {"initial_equity": float("nan"), "periods_per_year": 252},
    ],
)
def test_invalid_equity_or_annualization_is_rejected(kwargs):
    with pytest.raises((TypeError, ValueError)):
        calculate_backtest_metrics([0.01, -0.01], **kwargs)


@pytest.mark.parametrize("returns", [[], [float("nan")], [float("inf")], [-1.01], [True]])
def test_invalid_return_series_is_rejected(returns):
    with pytest.raises((TypeError, ValueError)):
        calculate_backtest_metrics(
            returns,
            initial_equity=1000,
            periods_per_year=252,
        )


def test_single_period_has_no_sharpe_estimate():
    result = calculate_backtest_metrics(
        [0.02],
        initial_equity=1000,
        periods_per_year=252,
    )
    assert result.annualized_sharpe is None
