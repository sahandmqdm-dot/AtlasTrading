from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.market_data.bybit_snapshot import BybitSnapshotAssembler
from atlas.market_data.snapshot import FuturesRiskTier, RiskTierSnapshot


class StubBybit:
    name = "bybit"
    market_type = "linear"

    def __init__(self, timestamp=None, mark_symbol="BTCUSDT", metric_symbol="BTCUSDT"):
        self.timestamp = timestamp or datetime.now(UTC) - timedelta(seconds=2)
        self.mark_symbol = mark_symbol
        self.metric_symbol = metric_symbol

    def fetch_ohlcv(self, symbol, timeframe, limit):
        interval_seconds = {
            "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
            "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
            "12h": 43200, "1d": 86400, "1w": 604800,
        }[timeframe]
        return [
            OHLCV(
                # Model a genuinely closed exchange candle, not the current bar.
                timestamp=datetime.now(UTC) - timedelta(seconds=interval_seconds + 60),
                open=Decimal("100"),
                high=Decimal("105"),
                low=Decimal("98"),
                close=Decimal("102"),
                volume=Decimal("12"),
                symbol=symbol,
                timeframe=timeframe,
                source="bybit",
            )
        ]

    def fetch_mark_price(self, symbol):
        return {
            "symbol": self.mark_symbol,
            "mark_price": 102.1,
            "index_price": 102.0,
            "last_price": 102.2,
            "timestamp": self.timestamp.isoformat(),
            "source": "bybit",
        }

    def fetch_risk_tiers(self, symbol):
        return (
            FuturesRiskTier(
                1,
                Decimal("0"),
                Decimal("100000"),
                Decimal("0.005"),
                Decimal("100"),
                "bybit",
                Decimal("0"),
            ),
        )

    def fetch_risk_tier_snapshot(self, symbol):
        return RiskTierSnapshot(
            provider="bybit",
            symbol=symbol,
            tiers=self.fetch_risk_tiers(symbol),
            observed_at=None,
            received_at=datetime.now(UTC),
            source_event_id=None,
            raw_payload_hash="a" * 64,
            endpoint="/v5/market/risk-limit",
        )

    def fetch_current_derivatives_metrics(self, symbol):
        return {
            "symbol": self.metric_symbol,
            "funding_rate": 0.0001,
            "open_interest": 5000.0,
            "timestamp": self.timestamp.isoformat(),
            "source": "bybit",
        }


def test_bybit_snapshot_assembler_returns_coherent_linear_snapshot():
    provider = StubBybit()
    snapshot = BybitSnapshotAssembler(provider).fetch("BTC/USDT", "15m", 100)
    assert snapshot.provider == "bybit"
    assert snapshot.symbol == "BTCUSDT"
    assert snapshot.contract_id == "BTCUSDT"
    assert snapshot.mark_price == Decimal("102.1")
    assert snapshot.index_price == Decimal("102.0")
    assert snapshot.funding_rate == Decimal("0.0001")
    assert snapshot.open_interest == Decimal("5000.0")
    assert len(snapshot.risk_tiers) == 1
    assert snapshot.risk_tiers[0].source == "bybit"
    assert snapshot.risk_tiers_observed_at is None
    assert snapshot.risk_tiers_received_at is not None
    assert snapshot.risk_tiers_pit_eligible is False
    assert [item.field_key for item in snapshot.field_provenance] == [
        "mark_price", "index_price", "funding_rate", "open_interest"
    ]
    assert all(item.available_at is None for item in snapshot.field_provenance)
    assert all(not item.pit_eligible for item in snapshot.field_provenance)


def test_bybit_snapshot_assembler_preserves_provider_response_lineage():
    provider = StubBybit()
    response_time = provider.timestamp.isoformat()
    received_time = datetime.now(UTC).isoformat()
    shared = {
        "source_event_id": "bybit:linear:BTCUSDT:ticker:derived-test-key",
        "observed_at": response_time,
        "received_at": received_time,
        "timestamp_precision": "ms",
        "raw_payload_hash": "b" * 64,
        "source_timestamp_kind": "response_time",
    }
    provider.fetch_mark_price = lambda symbol: {
        "symbol": "BTCUSDT", "mark_price": 102.1, "index_price": 102.0,
        "last_price": 102.2, "timestamp": response_time, "source": "bybit",
        **shared,
    }
    provider.fetch_current_derivatives_metrics = lambda symbol: {
        "symbol": "BTCUSDT", "funding_rate": 0.0001, "open_interest": 5000.0,
        "timestamp": response_time, "source": "bybit", **shared,
    }

    snapshot = BybitSnapshotAssembler(provider).fetch("BTCUSDT", "15m")
    by_key = {item.field_key: item for item in snapshot.field_provenance}
    assert by_key["mark_price"].source_event_id == shared["source_event_id"]
    assert by_key["index_price"].raw_payload_hash == "b" * 64
    assert by_key["funding_rate"].observed_at is None
    assert by_key["funding_rate"].available_at == provider.timestamp
    assert by_key["open_interest"].received_at is not None
    # Response time is retained as provider availability, not field observation.
    assert all(item.observed_at is None for item in snapshot.field_provenance)
    assert all(item.available_at == provider.timestamp for item in snapshot.field_provenance)
    assert all(item.source_timestamp_kind == "response_time" for item in snapshot.field_provenance)
    assert all(not item.pit_eligible for item in snapshot.field_provenance)


def test_bybit_snapshot_assembler_rejects_missing_exchange_risk_tiers():
    provider = StubBybit()
    provider.fetch_risk_tiers = lambda symbol: ()
    with pytest.raises(ValueError, match="risk tiers unavailable"):
        BybitSnapshotAssembler(provider).fetch("BTCUSDT", "15m")


def test_bybit_snapshot_assembler_rejects_symbol_mismatch():
    with pytest.raises(ValueError, match="mismatched symbols"):
        BybitSnapshotAssembler(StubBybit(mark_symbol="ETHUSDT")).fetch("BTCUSDT", "15m")


def test_bybit_snapshot_assembler_rejects_timestamp_divergence():
    provider = StubBybit()
    provider.fetch_current_derivatives_metrics = lambda symbol: {
        "symbol": symbol,
        "funding_rate": 0.0001,
        "open_interest": 1000.0,
        "timestamp": (provider.timestamp + timedelta(seconds=11)).isoformat(),
        "source": "bybit",
    }
    with pytest.raises(ValueError, match="timestamps diverge"):
        BybitSnapshotAssembler(provider).fetch("BTCUSDT", "15m")


def test_bybit_snapshot_assembler_rejects_spot_provider():
    provider = StubBybit()
    provider.market_type = "spot"
    with pytest.raises(ValueError, match="linear futures"):
        BybitSnapshotAssembler(provider)


def test_bybit_snapshot_assembler_never_promotes_receive_time_to_observed_at():
    snapshot = BybitSnapshotAssembler(StubBybit()).fetch("BTCUSDT", "15m")
    assert snapshot.risk_tiers_observed_at is None
    assert snapshot.risk_tiers_received_at is not None
    assert snapshot.risk_tiers_pit_eligible is False
