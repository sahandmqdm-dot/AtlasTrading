from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.analysis.forecast_ledger import (
    ForecastDirection,
    ForecastRecord,
    OutcomeLabel,
    label_forward_outcome,
)


def forecast(**changes):
    values = {
        "prediction_id": "pred-001",
        "symbol": "BTC-USDT-SWAP",
        "timeframe": "15m",
        "source": "okx",
        "agent": "trend_analysis",
        "direction": ForecastDirection.LONG,
        "strength": 0.7,
        "regime": "trend_up",
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "horizon_bars": 4,
        "reference_price": Decimal("100"),
        "strategy_version": "research-v1",
    }
    values.update(changes)
    return ForecastRecord(**values)


def test_forecast_contract_accepts_valid_record():
    record = forecast()
    assert record.horizon_bars == 4
    assert record.strength == 0.7


@pytest.mark.parametrize(
    "changes",
    [
        {"prediction_id": ""},
        {"symbol": " "},
        {"strength": 1.1},
        {"strength": float("nan")},
        {"horizon_bars": 0},
        {"horizon_bars": True},
        {"reference_price": Decimal("NaN")},
        {"reference_price": Decimal("0")},
        {"created_at": datetime(2026, 1, 1)},
    ],
)
def test_invalid_forecast_contract_is_rejected(changes):
    with pytest.raises((TypeError, ValueError)):
        forecast(**changes)


def test_long_forecast_is_labeled_win_at_horizon():
    result = label_forward_outcome(
        forecast(),
        evaluated_at=datetime(2026, 1, 1, 1, tzinfo=UTC),
        exit_price=Decimal("101"),
    )
    assert result.label == OutcomeLabel.WIN
    assert result.market_return_pct == Decimal("1.00")
    assert result.directional_return_pct == Decimal("1.00")


def test_short_forecast_uses_inverse_directional_return():
    result = label_forward_outcome(
        forecast(direction=ForecastDirection.SHORT),
        evaluated_at=datetime(2026, 1, 1, 1, tzinfo=UTC),
        exit_price=Decimal("99"),
    )
    assert result.label == OutcomeLabel.WIN
    assert result.market_return_pct == Decimal("-1.00")
    assert result.directional_return_pct == Decimal("1.00")


def test_neutral_band_is_applied_in_basis_points():
    result = label_forward_outcome(
        forecast(),
        evaluated_at=datetime(2026, 1, 1, 1, tzinfo=UTC),
        exit_price=Decimal("100.02"),
        neutral_band_bps=Decimal("3"),
    )
    assert result.label == OutcomeLabel.NEUTRAL


def test_loss_is_labeled_for_adverse_move():
    result = label_forward_outcome(
        forecast(),
        evaluated_at=datetime(2026, 1, 1, 1, tzinfo=UTC),
        exit_price=Decimal("98"),
    )
    assert result.label == OutcomeLabel.LOSS


def test_evaluation_must_be_after_forecast_creation():
    with pytest.raises(ValueError, match="later than forecast creation"):
        label_forward_outcome(
            forecast(),
            evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
            exit_price=Decimal("101"),
        )


def test_invalid_exit_price_and_neutral_band_are_rejected():
    with pytest.raises(ValueError, match="exit_price"):
        label_forward_outcome(
            forecast(),
            evaluated_at=datetime(2026, 1, 1, 1, tzinfo=UTC),
            exit_price=Decimal("-1"),
        )
    with pytest.raises(ValueError, match="neutral_band_bps"):
        label_forward_outcome(
            forecast(),
            evaluated_at=datetime(2026, 1, 1, 1, tzinfo=UTC),
            exit_price=Decimal("101"),
            neutral_band_bps=Decimal("-1"),
        )
