from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.market_data.snapshot import (
    FieldProvenance,
    FuturesRiskTier,
    FuturesSnapshot,
    FuturesSnapshotError,
    FuturesSnapshotGate,
)

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def test_response_clock_cannot_make_field_pit_eligible_even_with_event_id():
    field = FieldProvenance(
        field_key="mark_price",
        provider="bybit",
        source_event_id="synthetic-id",
        observed_at=NOW - timedelta(seconds=1),
        available_at=NOW,
        received_at=NOW,
        timestamp_precision="ms",
        raw_payload_hash="a" * 64,
        source_timestamp_kind="response_time",
    )
    assert field.pit_eligible is False


@pytest.mark.parametrize(
    "timestamp_kind",
    ["server_time", "response", "exchange_server_timestamp", "", None],
)
def test_unknown_timestamp_semantics_fail_closed(timestamp_kind):
    field = FieldProvenance(
        field_key="mark_price",
        provider="okx",
        source_event_id="derived-id",
        observed_at=NOW - timedelta(seconds=1),
        available_at=NOW,
        received_at=NOW,
        timestamp_precision="ms",
        raw_payload_hash="a" * 64,
        source_timestamp_kind=timestamp_kind,
    )
    assert field.pit_eligible is False


@pytest.mark.parametrize("timestamp_kind", ["source_row_timestamp", "provider_event_time"])
def test_reviewed_timestamp_semantics_can_be_pit_eligible(timestamp_kind):
    field = FieldProvenance(
        field_key="mark_price",
        provider="okx",
        source_event_id="source-row-key",
        observed_at=NOW - timedelta(seconds=1),
        available_at=NOW,
        received_at=NOW,
        timestamp_precision="ms",
        raw_payload_hash="a" * 64,
        source_timestamp_kind=timestamp_kind,
    )
    assert field.pit_eligible is True


def candle(ts=NOW - timedelta(seconds=90), source="bybit", symbol="BTCUSDT", timeframe="1m"):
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
        risk_tiers_observed_at=NOW,
        risk_tiers_received_at=NOW,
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


def test_open_candle_is_rejected_until_interval_closes():
    opening_time = NOW - timedelta(seconds=30)
    with pytest.raises(FuturesSnapshotError, match="not closed"):
        gate().validate(snapshot(candles=(candle(ts=opening_time),)))


def test_candle_freshness_is_measured_from_close_not_open():
    # Opened 150s ago, closed 90s ago: within the 120s post-close budget.
    recent_closed = candle(ts=NOW - timedelta(seconds=150))
    assert gate().validate(snapshot(candles=(recent_closed,))) is not None


def test_candle_becomes_stale_only_after_post_close_budget():
    # Opened 181s ago, closed 121s ago: one second beyond the budget.
    stale_closed = candle(ts=NOW - timedelta(seconds=181))
    with pytest.raises(FuturesSnapshotError, match="stale"):
        gate().validate(snapshot(candles=(stale_closed,)))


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


def test_stale_or_missing_risk_tier_timestamp_is_rejected():
    with pytest.raises(FuturesSnapshotError, match="stale"):
        gate().validate(snapshot(risk_tiers_observed_at=NOW - timedelta(minutes=16)))
    with pytest.raises(FuturesSnapshotError, match="timestamp is missing"):
        gate().validate(snapshot(risk_tiers_observed_at=None, risk_tiers_received_at=None))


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


def test_risk_tiers_without_provider_observation_are_operational_but_not_pit_eligible():
    value = snapshot(risk_tiers_observed_at=None, risk_tiers_received_at=NOW)
    assert gate().validate(value) is value
    assert value.risk_tiers_pit_eligible is False


def test_stale_risk_tier_receive_time_is_rejected_even_without_observation_time():
    value = snapshot(
        risk_tiers_observed_at=None,
        risk_tiers_received_at=NOW - timedelta(minutes=16),
    )
    with pytest.raises(FuturesSnapshotError, match="stale"):
        gate().validate(value)
