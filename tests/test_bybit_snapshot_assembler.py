from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.market_data.bybit_snapshot import BybitSnapshotAssembler


class StubBybit:
    name = "bybit"
    market_type = "linear"

    def __init__(self, timestamp=None, mark_symbol="BTCUSDT", metric_symbol="BTCUSDT"):
        self.timestamp = timestamp or datetime.now(UTC) - timedelta(seconds=2)
        self.mark_symbol = mark_symbol
        self.metric_symbol = metric_symbol

    def fetch_ohlcv(self, symbol, timeframe, limit):
        return [
            OHLCV(
                timestamp=datetime.now(UTC) - timedelta(minutes=1),
                open=Decimal("100"), high=Decimal("105"), low=Decimal("98"),
                close=Decimal("102"), volume=Decimal("12"),
                symbol=symbol, timeframe=timeframe, source="bybit",
            )
        ]

    def fetch_mark_price(self, symbol):
        return {
            "symbol": self.mark_symbol, "mark_price": 102.1, "index_price": 102.0,
            "last_price": 102.2, "timestamp": self.timestamp.isoformat(), "source": "bybit",
        }

    def fetch_current_derivatives_metrics(self, symbol):
        return {
            "symbol": self.metric_symbol, "funding_rate": 0.0001, "open_interest": 5000.0,
            "timestamp": self.timestamp.isoformat(), "source": "bybit",
        }

    def fetch_position_tiers(self, symbol):
        return [{
            "tier": 1, "min_notional": 0.0, "max_notional": 200000.0,
            "maintenance_margin_rate": 0.005, "initial_margin_rate": 0.01,
            "max_leverage": 100.0, "maintenance_margin_deduction": 0.0,
            "symbol": symbol, "source": "bybit_public_risk_limit",
        }]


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
    assert snapshot.risk_tiers[0].maintenance_margin_rate == Decimal("0.005")
    assert snapshot.risk_tiers[0].initial_margin_rate == Decimal("0.01")
    assert snapshot.risk_tiers[0].source == "bybit_public_risk_limit"
    assert snapshot.risk_tiers_fetched_at is not None


def test_bybit_snapshot_assembler_rejects_symbol_mismatch():
    with pytest.raises(ValueError, match="mismatched symbols"):
        BybitSnapshotAssembler(StubBybit(mark_symbol="ETHUSDT")).fetch("BTCUSDT", "15m")


def test_bybit_snapshot_assembler_rejects_timestamp_divergence():
    provider = StubBybit()
    provider.fetch_current_derivatives_metrics = lambda symbol: {
        "symbol": symbol, "funding_rate": 0.0001, "open_interest": 1000.0,
        "timestamp": (provider.timestamp + timedelta(seconds=11)).isoformat(), "source": "bybit",
    }
    with pytest.raises(ValueError, match="timestamps diverge"):
        BybitSnapshotAssembler(provider).fetch("BTCUSDT", "15m")


def test_bybit_snapshot_assembler_rejects_spot_provider():
    provider = StubBybit()
    provider.market_type = "spot"
    with pytest.raises(ValueError, match="linear futures"):
        BybitSnapshotAssembler(provider)


def test_bybit_snapshot_fails_closed_when_exchange_risk_tiers_unavailable():
    provider = StubBybit()
    provider.fetch_position_tiers = lambda symbol: []
    with pytest.raises(ValueError, match="no usable risk tiers"):
        BybitSnapshotAssembler(provider).fetch("BTCUSDT", "15m")
