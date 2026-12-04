from datetime import UTC, datetime, timedelta
from decimal import Decimal
from dataclasses import replace

import pytest

from atlas.market_data.base import OHLCV
from atlas.market_data.snapshot import (
    FuturesRiskTier, FuturesSnapshot, FuturesSnapshotRouter,
    FuturesSnapshotRouterError,
)

NOW = datetime.now(UTC)

def make_snapshot(provider="bybit", symbol="BTCUSDT", contract="BTCUSDT", candle_age_seconds=30):
    now = datetime.now(UTC)
    candle = OHLCV(
        timestamp=now - timedelta(seconds=candle_age_seconds), open=Decimal("100"),
        high=Decimal("105"), low=Decimal("98"), close=Decimal("102"),
        volume=Decimal("10"), symbol=symbol, timeframe="15m", source=provider,
    )
    tier = FuturesRiskTier(1, Decimal("0"), Decimal("100000"),
        Decimal("0.005"), Decimal("50"), "exchange_api")
    return FuturesSnapshot(
        provider=provider, symbol=symbol, contract_id=contract, observed_at=now,
        candles=(candle,), mark_price=Decimal("102"), index_price=Decimal("101.9"),
        funding_rate=Decimal("0.0001"), open_interest=Decimal("1000"),
        risk_tiers=(tier,), risk_tiers_fetched_at=now,
    )

class StubProvider:
    def __init__(self, name): self.name = name

class StubAssembler:
    def __init__(self, name, result=None, error=None):
        self.provider = StubProvider(name)
        self.result, self.error = result, error
        self.calls = 0
    def fetch(self, symbol, timeframe, limit):
        self.calls += 1
        if self.error: raise self.error
        return self.result

def test_router_returns_first_complete_snapshot_with_provenance():
    a = StubAssembler("bybit", make_snapshot())
    result = FuturesSnapshotRouter([a]).fetch("BTCUSDT", "15m", 50)
    assert result.snapshot.provider == "bybit"
    assert result.snapshot.mark_price == Decimal("102")
    assert result.attempts == ()
    assert a.calls == 1

def test_incomplete_first_provider_fails_over_as_whole_snapshot():
    bad = make_snapshot(provider="bitget")
    bad = replace(bad, mark_price=Decimal("0"))
    first = StubAssembler("bitget", bad)
    second = StubAssembler("bybit", make_snapshot())
    result = FuturesSnapshotRouter([first, second]).fetch("BTCUSDT", "15m")
    assert result.snapshot.provider == "bybit"
    assert len(result.attempts) == 1 and "bitget" in result.attempts[0]
    assert first.calls == second.calls == 1

@pytest.mark.parametrize(("assembler_name", "bad"), [
    ("bybit", make_snapshot(symbol="ETHUSDT")),
    ("bybit", make_snapshot(contract="ETHUSDT")),
    ("bybit", make_snapshot(provider="other")),
])
def test_router_rejects_identity_or_provider_mismatch(assembler_name, bad):
    with pytest.raises(FuturesSnapshotRouterError):
        FuturesSnapshotRouter([StubAssembler(assembler_name, bad)]).fetch("BTCUSDT", "15m")

def test_router_does_not_accept_missing_mark_or_stale_snapshot():
    missing = make_snapshot()
    missing = FuturesSnapshot(
        provider=missing.provider, symbol=missing.symbol, contract_id=missing.contract_id,
        observed_at=missing.observed_at, candles=missing.candles, mark_price=Decimal("0"),
        index_price=missing.index_price, funding_rate=missing.funding_rate,
        open_interest=missing.open_interest, risk_tiers=missing.risk_tiers,
        risk_tiers_fetched_at=missing.risk_tiers_fetched_at,
    )
    with pytest.raises(FuturesSnapshotRouterError):
        FuturesSnapshotRouter([StubAssembler("bybit", missing)]).fetch("BTCUSDT", "15m")

def test_router_rejects_empty_assemblers_and_invalid_limit():
    with pytest.raises(ValueError): FuturesSnapshotRouter([])
    router = FuturesSnapshotRouter([StubAssembler("bybit", make_snapshot())])
    with pytest.raises(ValueError): router.fetch("BTCUSDT", "15m", True)


def test_router_uses_timeframe_aware_candle_freshness():
    # A completed 15m candle can be up to 30m old while Mark remains fresh.
    snapshot = make_snapshot(candle_age_seconds=10 * 60)
    result = FuturesSnapshotRouter([StubAssembler("bybit", snapshot)]).fetch(
        "BTCUSDT", "15m", 50
    )
    assert result.snapshot.provider == "bybit"


def test_bybit_ohlcv_failure_routes_complete_risk_snapshot_from_bitget_only():
    """The selected OHLCV venue must also supply Mark/Index/Funding/OI/tiers."""
    from atlas.market_data.base import ProviderCapabilities
    from atlas.market_data.provider_snapshot import BitgetSnapshotAssembler
    from atlas.market_data.router import FuturesOHLCVRouter

    class BybitUnavailable:
        name = "bybit"

        def capabilities(self):
            return ProviderCapabilities(futures_ohlcv=True)

        def fetch_ohlcv(self, symbol, timeframe, limit):
            raise RuntimeError("simulated Bybit OHLCV outage")

    class BitgetReadOnly:
        name = "bitget"

        def capabilities(self):
            return ProviderCapabilities(futures_ohlcv=True)

        def fetch_ohlcv(self, symbol, timeframe, limit):
            now = datetime.now(UTC)
            interval = 900
            last_open = int(now.timestamp()) // interval * interval - interval
            candles = []
            for index in range(3):
                close = Decimal("100") + Decimal(index)
                candles.append(OHLCV(
                    timestamp=datetime.fromtimestamp(last_open - interval * (2-index), tz=UTC),
                    open=close, high=close + Decimal("1"), low=close - Decimal("1"),
                    close=close, volume=Decimal("10"), symbol=symbol,
                    timeframe=timeframe, source=self.name,
                ))
            return candles[-limit:]

        def fetch_mark_price(self, symbol):
            return {
                "symbol": symbol, "mark_price": "102", "index_price": "101.9",
                "timestamp": datetime.now(UTC).isoformat(), "source": self.name,
            }

        def fetch_current_derivatives_metrics(self, symbol):
            return {
                "symbol": symbol, "funding_rate": "0.0001", "open_interest": "1000",
                "timestamp": datetime.now(UTC).isoformat(), "source": self.name,
            }

        def fetch_position_tiers(self, symbol):
            return [{
                "tier": 1, "min_notional": "0", "max_notional": "100000",
                "maintenance_margin_rate": "0.005", "max_leverage": "50",
                "maintenance_margin_deduction": "0",
                "maintenance_margin_deduction_verified": False,
                "source": "bitget_public_position_tier", "symbol": symbol,
            }]

    bybit = BybitUnavailable()
    bitget = BitgetReadOnly()
    ohlcv_route = FuturesOHLCVRouter([bybit, bitget]).fetch_futures_ohlcv(
        "BTCUSDT", "15m", 50, min_candles=2
    )
    assert ohlcv_route.provider == "bitget"
    assert ohlcv_route.attempts and "bybit" in ohlcv_route.attempts[0]
    assert {c.source for c in ohlcv_route.candles} == {"bitget"}

    # Pin the risk snapshot to the selected OHLCV venue; no Bybit/OKX fallback.
    snapshot_route = FuturesSnapshotRouter([
        StubAssembler("bitget", BitgetSnapshotAssembler(bitget).fetch("BTCUSDT", "15m", 50))
    ]).fetch("BTCUSDT", "15m", 50)
    snapshot = snapshot_route.snapshot
    assert snapshot.provider == ohlcv_route.provider == "bitget"
    assert snapshot.symbol == snapshot.contract_id == "BTCUSDT"
    assert {c.source for c in snapshot.candles} == {"bitget"}
    assert snapshot.mark_price == Decimal("102")
    assert snapshot.index_price == Decimal("101.9")
    assert snapshot.funding_rate == Decimal("0.0001")
    assert snapshot.open_interest == Decimal("1000")
    assert snapshot.risk_tiers and snapshot.risk_tiers[0].source == "bitget_public_position_tier"
    assert snapshot.risk_tiers[0].maintenance_margin_deduction_verified is False


def test_selected_bitget_snapshot_failure_does_not_borrow_bybit_mark_or_tiers():
    from atlas.market_data.provider_snapshot import BitgetSnapshotAssembler

    class InvalidBitget:
        name = "bitget"
        def fetch_ohlcv(self, symbol, timeframe, limit):
            interval = 900
            last_open = int(datetime.now(UTC).timestamp()) // interval * interval - interval
            candle = OHLCV(
                timestamp=datetime.fromtimestamp(last_open, tz=UTC),
                open=Decimal("100"), high=Decimal("102"), low=Decimal("99"),
                close=Decimal("101"), volume=Decimal("10"), symbol=symbol,
                timeframe=timeframe, source=self.name,
            )
            return [candle]
        def fetch_mark_price(self, symbol):
            return {"symbol": symbol, "mark_price": "0", "index_price": "101",
                    "timestamp": datetime.now(UTC).isoformat(), "source": self.name}
        def fetch_current_derivatives_metrics(self, symbol):
            return {"symbol": symbol, "funding_rate": "0", "open_interest": "10",
                    "timestamp": datetime.now(UTC).isoformat(), "source": self.name}
        def fetch_position_tiers(self, symbol):
            raise AssertionError("tiers must not be used after invalid Mark")

    assembler = BitgetSnapshotAssembler(InvalidBitget())
    with pytest.raises(FuturesSnapshotRouterError):
        FuturesSnapshotRouter([assembler]).fetch("BTCUSDT", "15m", 50)
