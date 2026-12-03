from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.analysis.forecast_ledger import (
    ForecastDirection,
    ForecastRecord,
    ForecastOutcome,
    OutcomeLabel,
)
from atlas.analysis.performance import evaluate_agent_performance


def make_forecast(index, *, agent="trend_analysis", regime="trend_up", timeframe="15m"):
    return ForecastRecord(
        prediction_id=f"p-{index}",
        symbol="BTC-USDT-SWAP",
        timeframe=timeframe,
        source="okx",
        agent=agent,
        direction=ForecastDirection.LONG,
        strength=0.7,
        regime=regime,
        created_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
        horizon_bars=4,
        reference_price=Decimal("100"),
        strategy_version="v1",
    )


def make_outcome(forecast, *, label=OutcomeLabel.WIN, ret="1", evaluated_at=None):
    value = Decimal(ret)
    return ForecastOutcome(
        prediction_id=forecast.prediction_id,
        evaluated_at=evaluated_at or forecast.created_at + timedelta(hours=1),
        exit_price=Decimal("100") * (Decimal("1") + value / Decimal("100")),
        market_return_pct=value,
        directional_return_pct=value,
        label=label,
    )


def test_metrics_group_by_agent_regime_and_timeframe():
    forecasts = [
        make_forecast(0),
        make_forecast(1),
        make_forecast(2, regime="range_or_transition"),
        make_forecast(3, agent="order_flow"),
    ]
    outcomes = [make_outcome(item) for item in forecasts]
    reports = evaluate_agent_performance(
        forecasts, outcomes, as_of=datetime(2026, 1, 2, tzinfo=UTC), min_samples=2
    )
    assert len(reports) == 3
    assert {item.agent for item in reports} == {"trend_analysis", "order_flow"}


def test_neutral_outcomes_reduce_coverage_not_decisive_win_rate():
    forecasts = [make_forecast(i) for i in range(3)]
    outcomes = [
        make_outcome(forecasts[0], label=OutcomeLabel.WIN, ret="2"),
        make_outcome(forecasts[1], label=OutcomeLabel.LOSS, ret="-1"),
        make_outcome(forecasts[2], label=OutcomeLabel.NEUTRAL, ret="0"),
    ]
    report = evaluate_agent_performance(
        forecasts, outcomes, as_of=datetime(2026, 1, 2, tzinfo=UTC)
    )[0]
    assert report.sample_count == 3
    assert report.decisive_count == 2
    assert report.coverage == pytest.approx(2 / 3)
    assert report.win_rate == pytest.approx(0.5)
    assert report.expectancy_pct == pytest.approx(1 / 3)


def test_future_outcomes_are_excluded_from_as_of_snapshot():
    forecasts = [make_forecast(0), make_forecast(1)]
    outcomes = [
        make_outcome(forecasts[0]),
        make_outcome(
            forecasts[1],
            evaluated_at=datetime(2026, 1, 5, tzinfo=UTC),
        ),
    ]
    report = evaluate_agent_performance(
        forecasts, outcomes, as_of=datetime(2026, 1, 3, tzinfo=UTC)
    )[0]
    assert report.sample_count == 1


def test_agent_not_qualified_below_minimum_sample_size():
    forecasts = [make_forecast(i) for i in range(10)]
    outcomes = [make_outcome(item) for item in forecasts]
    report = evaluate_agent_performance(
        forecasts, outcomes, as_of=datetime(2026, 1, 2, tzinfo=UTC), min_samples=30
    )[0]
    assert report.qualified is False
    assert report.win_rate_wilson_lower is not None
    assert report.win_rate_wilson_lower < report.win_rate


def test_duplicate_forecast_ids_are_rejected():
    forecast = make_forecast(0)
    with pytest.raises(ValueError, match="duplicate prediction_id"):
        evaluate_agent_performance(
            [forecast, forecast], [],
            as_of=datetime(2026, 1, 2, tzinfo=UTC),
        )


def test_orphan_outcome_is_rejected():
    orphan = make_outcome(make_forecast(99))
    with pytest.raises(ValueError, match="no matching forecast"):
        evaluate_agent_performance(
            [], [orphan], as_of=datetime(2026, 1, 2, tzinfo=UTC)
        )


def test_invalid_as_of_and_sample_threshold_are_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate_agent_performance([], [], as_of=datetime(2026, 1, 2))
    with pytest.raises(ValueError, match="positive integer"):
        evaluate_agent_performance(
            [], [], as_of=datetime(2026, 1, 2, tzinfo=UTC), min_samples=0
        )
