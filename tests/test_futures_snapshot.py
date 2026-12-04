from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.market_data.snapshot import (
    FuturesRiskTier,
    FuturesSnapshot,
    FuturesSnapshotError,
    FuturesSnapshotGate,
)

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def candle(ts=NOW - timedelta(seconds=30), source="bybit", symbol="BTCUSDT", timeframe="1m"):
    return OHLCV(
        ts,
        Decimal("100"),
        Decimal("110"),
        Decimal("95"),
        Decimal("105"),
        Decimal("10"),
        symbol,
        timeframe,
        source,
    )


def snapshot(**changes):
    values = dict(
        provider="bybit",
        symbol="BTCUSDT",
        contract_id="BTCUSDT",
        observed_at=NOW,
        candles=(candle(),),
        mark_price=Decimal("105"),
        index_price=Decimal("104.5"),
        funding_rate=Decimal("0.0001"),
        open_interest=Decimal("500"),
        risk_tiers_fetched_at=NOW,
        risk_tiers=(
            FuturesRiskTier(
                1, Decimal("0"), Decimal("100000"), Decimal("0.005"), Decimal("100"), "exchange_api"
            ),
        ),
    )
    values.update(changes)
    return FuturesSnapshot(**values)


def gate():
    return FuturesSnapshotGate(clock=lambda: NOW)


def test_valid_snapshot_passes_gate():
    assert gate().validate(snapshot()) is not None


@pytest.mark.parametrize(
    "changes",
    [
        {"observed_at": NOW - timedelta(minutes=2)},
        {"mark_price": Decimal("0")},
        {"open_interest": Decimal("-1")},
        {"funding_rate": Decimal("NaN")},
        {"candles": ()},
        {"candles": (candle(source="okx"),)},
        {"candles": (candle(symbol="ETHUSDT"),)},
        {"candles": (candle(ts=NOW + timedelta(minutes=1)),)},
    ],
)
def test_invalid_snapshot_fails_closed(changes):
    with pytest.raises(FuturesSnapshotError):
        gate().validate(snapshot(**changes))


def test_stale_candle_rejected():
    old = candle(ts=NOW - timedelta(minutes=10))
    with pytest.raises(FuturesSnapshotError, match="stale"):
        gate().validate(snapshot(candles=(old,)))


def test_overlapping_tiers_rejected():
    tiers = (
        FuturesRiskTier(1, Decimal("0"), Decimal("100"), Decimal("0.01"), Decimal("20"), "api"),
        FuturesRiskTier(2, Decimal("90"), Decimal("200"), Decimal("0.02"), Decimal("10"), "api"),
    )
    with pytest.raises(FuturesSnapshotError, match="overlap"):
        gate().validate(snapshot(risk_tiers=tiers))


def test_mixed_timeframes_rejected():
    candles = (candle(), candle(ts=NOW - timedelta(seconds=20), timeframe="5m"))
    with pytest.raises(FuturesSnapshotError, match="mixed candle timeframes"):
        gate().validate(snapshot(candles=candles))


def test_candles_must_be_ordered_oldest_to_newest():
    candles = (
        candle(ts=NOW - timedelta(seconds=10)),
        candle(ts=NOW - timedelta(seconds=40)),
    )
    with pytest.raises(FuturesSnapshotError, match="ordered oldest"):
        gate().validate(snapshot(candles=candles))


from atlas.market_data.snapshot import MultiTimeframeSnapshotGate


def test_multi_timeframe_snapshot_builds_shared_id():
    one = snapshot(candles=(candle(timeframe="15m"),))
    two = snapshot(candles=(candle(timeframe="1h"),))
    result = MultiTimeframeSnapshotGate(snapshot_gate=gate()).validate([one, two])
    assert len(result.market_snapshot_id) == 24
    assert set(result.by_timeframe()) == {"15m", "1h"}
    assert result.provider == "bybit"


def test_multi_timeframe_snapshot_rejects_provider_mismatch():
    one = snapshot(candles=(candle(timeframe="15m"),))
    two = snapshot(provider="okx", candles=(candle(source="okx", timeframe="1h"),))
    with pytest.raises(FuturesSnapshotError, match="share provider"):
        MultiTimeframeSnapshotGate(snapshot_gate=gate()).validate([one, two])


def test_multi_timeframe_snapshot_rejects_observation_skew():
    one = snapshot(candles=(candle(timeframe="15m"),))
    two = snapshot(observed_at=NOW - timedelta(seconds=30), candles=(candle(timeframe="1h"),))
    with pytest.raises(FuturesSnapshotError, match="skew"):
        MultiTimeframeSnapshotGate(
            max_observation_skew_seconds=10, snapshot_gate=gate()
        ).validate([one, two])


def test_multi_timeframe_snapshot_rejects_duplicate_timeframe():
    one = snapshot(candles=(candle(timeframe="15m"),))
    two = snapshot(candles=(candle(timeframe="15m"),))
    with pytest.raises(FuturesSnapshotError, match="duplicate timeframe"):
        MultiTimeframeSnapshotGate(snapshot_gate=gate()).validate([one, two])


def test_risk_tiers_require_fresh_retrieval_timestamp():
    with pytest.raises(FuturesSnapshotError, match="retrieval timestamp"):
        gate().validate(snapshot(risk_tiers_fetched_at=None))
    with pytest.raises(FuturesSnapshotError, match="stale"):
        gate().validate(snapshot(risk_tiers_fetched_at=NOW - timedelta(minutes=16)))


def test_snapshot_gate_rejects_missing_candle_intervals():
    older = candle(ts=NOW - timedelta(seconds=150))
    newer = candle(ts=NOW - timedelta(seconds=30))
    with pytest.raises(FuturesSnapshotError, match="missing candle interval"):
        gate().validate(snapshot(candles=(older, newer)))


def test_snapshot_receive_timestamp_must_be_fresh_and_after_source_time():
    with pytest.raises(FuturesSnapshotError, match="receive time precedes"):
        gate().validate(snapshot(received_at=NOW - timedelta(seconds=10)))
    with pytest.raises(FuturesSnapshotError, match="receive time stale"):
        gate().validate(snapshot(received_at=NOW - timedelta(seconds=31)))
    assert gate().validate(snapshot(received_at=NOW + timedelta(seconds=1)))
