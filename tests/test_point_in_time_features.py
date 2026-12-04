from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.backtesting.strategies import trend_strategy
from atlas.research.point_in_time_features import (
    FEATURE_VERSION, PointInTimeFeatureError, build_point_in_time_trend_features,
)
from atlas.research.strategy_contract import StrategyDefinition, evaluate_strategy


def candles(*, source="bitget", count=80, start=None):
    start = start or datetime(2026, 12, 1, tzinfo=UTC)
    rows = []
    for i in range(count):
        close = Decimal("100") + Decimal(i) * Decimal("0.2")
        rows.append(OHLCV(
            timestamp=start + timedelta(minutes=15 * i),
            open=close - Decimal("0.05"), high=close + Decimal("0.5"),
            low=close - Decimal("0.5"), close=close,
            volume=Decimal("100") + Decimal(i % 7),
            symbol="BTCUSDT", timeframe="15m", source=source,
        ))
    return rows


def test_builds_closed_single_venue_point_in_time_features_and_strategy_output():
    rows = candles()
    as_of = rows[-1].timestamp + timedelta(minutes=15)
    features = build_point_in_time_trend_features(
        rows, as_of=as_of, expected_source="bitget"
    )
    assert features["feature_version"] == FEATURE_VERSION
    assert features["source"] == "bitget"
    assert features["closed_candle_count"] == 80
    assert features["data_timestamp"] == as_of.isoformat()
    assert len(features["dataset_fingerprint"]) == 64
    assert features["ema_fast"] > features["ema_slow"]
    definition = StrategyDefinition(
        strategy_id="trend-core", version="1.0.0",
        feature_version=FEATURE_VERSION, evidence_families=("TREND",),
        evaluator=trend_strategy,
    )
    result = evaluate_strategy(definition, features)
    assert result.side == "LONG"
    assert result.execution_authorized is False
    assert result.status == "RESEARCH_ONLY"


def test_rejects_mixed_venue_and_missing_expected_source():
    rows = candles()
    last = rows[-1]
    rows[-1] = OHLCV(last.timestamp, last.open, last.high, last.low, last.close,
                     last.volume, last.symbol, last.timeframe, "bybit")
    with pytest.raises(PointInTimeFeatureError, match="mixed or unexpected venue"):
        build_point_in_time_trend_features(
            rows, as_of=rows[-1].timestamp + timedelta(minutes=15), expected_source="bitget"
        )
    with pytest.raises(PointInTimeFeatureError, match="expected_source"):
        build_point_in_time_trend_features(
            candles(), as_of=datetime(2026, 12, 2, tzinfo=UTC), expected_source=" "
        )


def test_rejects_unclosed_last_candle_and_naive_as_of():
    rows = candles()
    with pytest.raises(PointInTimeFeatureError, match="not closed"):
        build_point_in_time_trend_features(
            rows, as_of=rows[-1].timestamp + timedelta(minutes=14), expected_source="bitget"
        )
    with pytest.raises(PointInTimeFeatureError, match="timezone-aware"):
        build_point_in_time_trend_features(
            rows, as_of=datetime(2026, 12, 2), expected_source="bitget"
        )


def test_rejects_stale_data_by_default_but_allows_explicit_historical_replay():
    rows = candles()
    close_time = rows[-1].timestamp + timedelta(minutes=15)
    stale_as_of = close_time + timedelta(hours=2)
    with pytest.raises(PointInTimeFeatureError, match="stale"):
        build_point_in_time_trend_features(rows, as_of=stale_as_of, expected_source="bitget")
    historical = build_point_in_time_trend_features(
        rows, as_of=close_time, expected_source="bitget", max_data_age_seconds=0
    )
    assert historical["data_age_seconds"] == 0


def test_rejects_invalid_staleness_threshold():
    rows = candles()
    with pytest.raises(PointInTimeFeatureError, match="non-negative integer"):
        build_point_in_time_trend_features(
            rows, as_of=rows[-1].timestamp + timedelta(minutes=15),
            expected_source="bitget", max_data_age_seconds=-1
        )


def test_rejects_gaps_and_insufficient_history():
    rows = candles()
    with pytest.raises(PointInTimeFeatureError, match="missing candle"):
        build_point_in_time_trend_features(
            rows[:20] + rows[21:], as_of=rows[-1].timestamp + timedelta(minutes=15),
            expected_source="bitget"
        )
    with pytest.raises(PointInTimeFeatureError, match="at least 60"):
        build_point_in_time_trend_features(
            rows[:59], as_of=rows[58].timestamp + timedelta(minutes=15), expected_source="bitget"
        )


def test_rejects_future_bar_and_mixed_instrument():
    rows = candles()
    with pytest.raises(PointInTimeFeatureError, match="not closed"):
        build_point_in_time_trend_features(
            rows, as_of=rows[-2].timestamp + timedelta(minutes=15), expected_source="bitget"
        )
    last = rows[-1]
    wrong = rows[:-1] + [OHLCV(last.timestamp, last.open, last.high, last.low,
        last.close, last.volume, "ETHUSDT", last.timeframe, "bitget")]
    with pytest.raises(PointInTimeFeatureError, match="one symbol"):
        build_point_in_time_trend_features(
            wrong, as_of=rows[-1].timestamp + timedelta(minutes=15), expected_source="bitget"
        )
