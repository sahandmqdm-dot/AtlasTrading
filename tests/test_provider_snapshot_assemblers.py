from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.market_data.provider_snapshot import BitgetSnapshotAssembler, OKXSnapshotAssembler
from atlas.market_data.snapshot import FuturesSnapshotError


def candle(symbol, source, timeframe="15m"):
    return OHLCV(
        timestamp=datetime.now(UTC) - timedelta(minutes=20),
        open=Decimal("99"), high=Decimal("102"), low=Decimal("98"),
        close=Decimal("100"), volume=Decimal("12"),
        symbol=symbol, timeframe=timeframe, source=source,
    )


class FakeBitget:
    name = "bitget"

    def fetch_ohlcv(self, symbol, timeframe, limit):
        return [candle(symbol, self.name, timeframe)]

    def fetch_mark_price(self, symbol):
        now = datetime.now(UTC).isoformat()
        return {
            "symbol": symbol, "source": self.name, "timestamp": now,
            "mark_price": "100", "index_price": "99.9",
        }

    def fetch_current_derivatives_metrics(self, symbol):
        now = datetime.now(UTC).isoformat()
        return {
            "symbol": symbol, "source": self.name, "timestamp": now,
            "funding_rate": "0.0001", "open_interest": "1000",
        }

    def fetch_position_tiers(self, symbol):
        return [{
            "tier": 1, "min_notional": "0", "max_notional": "50000",
            "maintenance_margin_rate": "0.004", "max_leverage": "100",
            "initial_margin_rate": None, "maintenance_margin_deduction": "0",
            "source": "bitget_public_position_tier",
        }]


class FakeOKX:
    name = "okx"

    @staticmethod
    def _instrument_id(symbol):
        return "BTC-USDT-SWAP"

    def fetch_ohlcv(self, symbol, timeframe, limit):
        return [candle("BTC-USDT-SWAP", self.name, timeframe)]

    def fetch_mark_price(self, symbol):
        now = datetime.now(UTC).isoformat()
        return {
            "symbol": "BTC-USDT-SWAP", "source": self.name, "timestamp": now,
            "mark_price": "100", "index_price": "99.9",
        }

    def fetch_derivatives_metrics(self, symbol):
        now = datetime.now(UTC).isoformat()
        return {
            "symbol": "BTC-USDT-SWAP", "source": self.name, "timestamp": now,
            "funding_rate": "0.0001", "open_interest": "1000",
        }

    def fetch_contract_value(self, symbol):
        return "0.01"

    def fetch_position_tiers(self, symbol):
        return [{
            "tier": 1, "min_size": "0", "max_size": "1000",
            "maintenance_margin_rate": "0.004", "initial_margin_rate": "0.01",
            "max_leverage": "100", "source": "okx_public_position_tiers",
        }]


def test_bitget_snapshot_assembler_preserves_one_venue_and_exchange_tiers():
    result = BitgetSnapshotAssembler(FakeBitget()).fetch("BTCUSDT", "15m", 50)
    assert result.provider == "bitget"
    assert result.contract_id == "BTCUSDT"
    assert result.mark_price == Decimal("100")
    assert result.risk_tiers[0].max_notional == Decimal("50000")
    assert result.risk_tiers[0].source == "bitget_public_position_tier"


def test_okx_snapshot_assembler_converts_contract_count_tiers_to_usdt_notional():
    result = OKXSnapshotAssembler(FakeOKX()).fetch("BTCUSDT", "15m", 50)
    assert result.provider == "okx"
    assert result.symbol == "BTCUSDT"
    assert result.contract_id == "BTCUSDT"
    assert result.candles[0].symbol == "BTCUSDT"
    # 1,000 contracts * 0.01 BTC/contract * 100 USDT/BTC.
    assert result.risk_tiers[0].max_notional == Decimal("1000.00")
    assert result.risk_tiers[0].source.endswith("contracts_to_usdt@mark")


def test_bitget_assembler_rejects_cross_provider_derivatives_metrics():
    provider = FakeBitget()
    provider.fetch_current_derivatives_metrics = lambda symbol: {
        **FakeBitget().fetch_current_derivatives_metrics(symbol), "source": "okx"
    }
    with pytest.raises(ValueError, match="provenance"):
        BitgetSnapshotAssembler(provider).fetch("BTCUSDT", "15m", 50)


def test_okx_assembler_rejects_divergent_source_timestamps():
    provider = FakeOKX()
    provider.fetch_derivatives_metrics = lambda symbol: {
        **FakeOKX().fetch_derivatives_metrics(symbol),
        "timestamp": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
    }
    with pytest.raises(ValueError, match="timestamps diverge"):
        OKXSnapshotAssembler(provider).fetch("BTCUSDT", "15m", 50)


def test_okx_assembler_rejects_invalid_contract_value():
    provider = FakeOKX()
    provider.fetch_contract_value = lambda symbol: "0"
    with pytest.raises(ValueError, match="contract value"):
        OKXSnapshotAssembler(provider).fetch("BTCUSDT", "15m", 50)


def test_bitget_assembler_filters_forming_candles():
    provider = FakeBitget()
    completed = OHLCV(
        timestamp=datetime.now(UTC) - timedelta(minutes=20),
        open=Decimal("99"), high=Decimal("102"), low=Decimal("98"),
        close=Decimal("100"), volume=Decimal("12"),
        symbol="BTCUSDT", timeframe="15m", source="bitget",
    )
    provider.fetch_ohlcv = lambda symbol, timeframe, limit: [
        completed,
        OHLCV(
            timestamp=datetime.now(UTC) - timedelta(minutes=2),
            open=Decimal("99"), high=Decimal("102"), low=Decimal("98"),
            close=Decimal("100"), volume=Decimal("12"),
            symbol=symbol, timeframe=timeframe, source="bitget",
        ),
    ]
    result = BitgetSnapshotAssembler(provider).fetch("BTCUSDT", "15m", 50)
    assert len(result.candles) == 1
    assert (datetime.now(UTC) - result.candles[-1].timestamp).total_seconds() > 900
