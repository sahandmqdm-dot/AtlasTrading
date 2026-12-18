import pytest

from atlas.trading.models import Direction
from atlas.trading.position_sizing import calculate_futures_position_size


def test_risk_sizing_accounts_for_stop_and_round_trip_costs():
    result = calculate_futures_position_size(
        Direction.LONG,
        100.0,
        95.0,
        account_equity=10_000.0,
        risk_pct=1.0,
        fee_rate_per_side=0.001,
        slippage_rate_per_side=0.001,
    )
    assert result.risk_budget_quote == pytest.approx(100.0)
    assert result.estimated_loss_at_stop_quote == pytest.approx(100.0)
    assert result.estimated_round_trip_cost_quote > 0
    assert result.effective_risk_pct == pytest.approx(1.0)
    assert result.capped_by_max_exposure is False


def test_risk_sizing_respects_equity_leverage_and_notional_caps():
    result = calculate_futures_position_size(
        Direction.SHORT,
        100.0,
        105.0,
        account_equity=1_000.0,
        risk_pct=5.0,
        max_leverage=2.0,
        max_quote_notional=500.0,
        fee_rate_per_side=0.0,
        slippage_rate_per_side=0.0,
    )
    assert result.quote_notional == pytest.approx(500.0)
    assert result.quantity == pytest.approx(5.0)
    assert result.capped_by_max_exposure is True
    assert result.effective_risk_pct == pytest.approx(2.5)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"entry_price": 0},
        {"stop_loss": 101.0},
        {"account_equity": 0},
        {"risk_pct": 0},
        {"risk_pct": 5.1},
        {"max_leverage": 0},
        {"fee_rate_per_side": float("nan")},
        {"max_quote_notional": -1},
    ],
)
def test_risk_sizing_rejects_invalid_inputs(kwargs):
    params = {
        "direction": Direction.LONG,
        "entry_price": 100.0,
        "stop_loss": 95.0,
        "account_equity": 10_000.0,
    }
    params.update(kwargs)
    with pytest.raises(ValueError):
        calculate_futures_position_size(**params)


def test_risk_sizing_requires_stop_on_correct_side_for_short():
    with pytest.raises(ValueError, match="SHORT stop-loss"):
        calculate_futures_position_size(Direction.SHORT, 100.0, 99.0, account_equity=10_000.0)
