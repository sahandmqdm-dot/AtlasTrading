from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from atlas.analysis.forecast_ledger import (
    ForecastDirection,
    ForecastOutcome,
    ForecastRecord,
    OutcomeLabel,
)
from atlas.analysis.forecast_store import ForecastStore


def make_forecast():
    return ForecastRecord(
        prediction_id="store-001",
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        source="okx",
        agent="trend_analysis",
        direction=ForecastDirection.LONG,
        strength=0.75,
        regime="trend_up",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        horizon_bars=4,
        reference_price=Decimal("100.00"),
        strategy_version="v1",
    )


def make_outcome():
    return ForecastOutcome(
        prediction_id="store-001",
        evaluated_at=datetime(2026, 1, 1, 1, tzinfo=UTC),
        exit_price=Decimal("101"),
        market_return_pct=Decimal("1"),
        directional_return_pct=Decimal("1"),
        label=OutcomeLabel.WIN,
    )


def test_forecast_persistence_round_trip_and_idempotency(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    forecast = make_forecast()
    assert store.save_forecast(forecast) is True
    assert store.save_forecast(forecast) is False
    forecasts, outcomes = store.load_records()
    assert forecasts == (forecast,)
    assert outcomes == ()


def test_outcome_requires_forecast_and_is_idempotent(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    outcome = make_outcome()
    with pytest.raises(ValueError, match="without its forecast"):
        store.save_outcome(outcome)
    store.save_forecast(make_forecast())
    assert store.save_outcome(outcome) is True
    assert store.save_outcome(outcome) is False
    forecasts, outcomes = store.load_records()
    assert len(forecasts) == len(outcomes) == 1
    assert outcomes[0] == outcome


def test_forecast_id_collision_is_rejected(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    store.save_forecast(make_forecast())
    with pytest.raises(ValueError, match="different forecast data"):
        store.save_forecast(replace(make_forecast(), agent="different"))


def test_outcome_before_forecast_creation_is_rejected(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    store.save_forecast(make_forecast())
    outcome = make_outcome().__class__(
        prediction_id="store-001",
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        exit_price=Decimal("100"),
        market_return_pct=Decimal("0"),
        directional_return_pct=Decimal("0"),
        label=OutcomeLabel.NEUTRAL,
    )
    with pytest.raises(ValueError, match="after forecast creation"):
        store.save_outcome(outcome)


def test_as_of_snapshot_hides_future_outcomes(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    store.save_forecast(make_forecast())
    store.save_outcome(make_outcome())
    _, outcomes = store.load_records(as_of=datetime(2026, 1, 1, 0, 30, tzinfo=UTC))
    assert outcomes == ()
    _, outcomes = store.load_records(as_of=datetime(2026, 1, 1, 2, tzinfo=UTC))
    assert len(outcomes) == 1


def test_naive_as_of_is_rejected(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    with pytest.raises(ValueError, match="timezone-aware"):
        store.load_records(as_of=datetime(2026, 1, 2))


def test_reference_candle_timestamp_round_trips_as_utc(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    forecast = replace(
        make_forecast(),
        reference_candle_at=datetime(2026, 1, 1, 3, 30, tzinfo=UTC),
    )
    store.save_forecast(forecast)
    forecasts, _ = store.load_records()
    assert forecasts[0].reference_candle_at == forecast.reference_candle_at
