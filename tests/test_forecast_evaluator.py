from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.analysis.forecast_evaluator import (
    EvaluationStatus,
    evaluate_forecast,
)
from atlas.analysis.forecast_ledger import ForecastDirection, ForecastRecord
from atlas.market_data.base import OHLCV


def _forecast(**changes):
    values = {
        "prediction_id": "eval-001",
        "symbol": "BTC-USDT-SWAP",
        "timeframe": "15m",
        "source": "okx",
        "agent": "trend_analysis",
        "direction": ForecastDirection.LONG,
        "strength": 0.8,
        "regime": "trend_up",
        "created_at": datetime(2026, 1, 1, 0, 15, tzinfo=UTC),
        "horizon_bars": 2,
        "reference_price": Decimal("100"),
        "strategy_version": "v1",
        "reference_candle_at": datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    }
    values.update(changes)
    return ForecastRecord(**values)


def _candles(*, missing=()):
    rows = []
    for index, close in enumerate(("100", "100.5", "101")):
        if index in missing:
            continue
        price = Decimal(close)
        rows.append(OHLCV(
            timestamp=datetime(2026, 1, 1, 0, 0, tzinfo=UTC) + timedelta(minutes=15 * index),
            open=price, high=price + Decimal("0.2"), low=price - Decimal("0.2"),
            close=price, volume=Decimal("100"), symbol="BTC-USDT-SWAP",
            timeframe="15m", source="okx",
        ))
    return rows


def test_evaluator_uses_exact_horizon_close_and_close_availability_time():
    result = evaluate_forecast(
        _forecast(), _candles(),
        as_of=datetime(2026, 1, 1, 0, 45, tzinfo=UTC),
    )
    assert result.status == EvaluationStatus.READY
    assert result.outcome is not None
    assert result.outcome.exit_price == Decimal("101")
    assert result.outcome.evaluated_at == datetime(2026, 1, 1, 0, 45, tzinfo=UTC)


def test_evaluator_waits_until_target_candle_is_closed():
    result = evaluate_forecast(
        _forecast(), _candles(),
        as_of=datetime(2026, 1, 1, 0, 44, tzinfo=UTC),
    )
    assert result.status == EvaluationStatus.PENDING
    assert result.outcome is None


def test_evaluator_rejects_missing_intermediate_candle():
    result = evaluate_forecast(
        _forecast(), _candles(missing=(1,)),
        as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    assert result.status == EvaluationStatus.INVALID
    assert "missing expected candle" in result.reason


def test_evaluator_rejects_missing_reference_and_mismatched_market():
    missing = evaluate_forecast(
        _forecast(), _candles(missing=(0,)),
        as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    assert missing.status == EvaluationStatus.INVALID
    wrong_source = [replace(row, source="other") for row in _candles()]
    mismatch = evaluate_forecast(
        _forecast(), wrong_source,
        as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    assert mismatch.status == EvaluationStatus.INVALID


def test_evaluator_requires_reference_price_to_match_anchor_close():
    result = evaluate_forecast(
        _forecast(reference_price=Decimal("99")), _candles(),
        as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    assert result.status == EvaluationStatus.INVALID
    assert "reference price" in result.reason


def test_evaluator_does_not_evaluate_forecast_created_before_anchor_close():
    result = evaluate_forecast(
        _forecast(created_at=datetime(2026, 1, 1, 0, 14, tzinfo=UTC)),
        _candles(), as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    assert result.status == EvaluationStatus.INVALID


def test_evaluator_marks_elapsed_but_unavailable_history_as_invalid():
    result = evaluate_forecast(
        _forecast(), _candles(missing=(1, 2)),
        as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    assert result.status == EvaluationStatus.INVALID
    assert "missing expected candle" in result.reason


def test_evaluator_rejects_empty_history_after_horizon_elapsed():
    result = evaluate_forecast(
        _forecast(), [],
        as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    assert result.status == EvaluationStatus.INVALID
    assert "unavailable" in result.reason
