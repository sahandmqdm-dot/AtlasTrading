"""Read-only assembly of a coherent Bybit linear-futures snapshot.

This service deliberately does not substitute spot data, invent risk tiers, or
perform order operations. It validates the assembled derivatives data before return.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.market_data.snapshot import (
    FuturesRiskTier,
    FuturesSnapshot,
    FuturesSnapshotGate,
)


class BybitSnapshotAssembler:
    """Fetch and validate candles, mark/index, funding and open interest."""

    def __init__(self, provider: BybitMarketDataProvider | None = None) -> None:
        self.provider = provider or BybitMarketDataProvider(market_type="linear")
        if self.provider.market_type != "linear":
            raise ValueError("snapshot assembly requires Bybit linear futures")

    def fetch(self, symbol: str, timeframe: str, limit: int = 200) -> FuturesSnapshot:
        normalized = symbol.strip().upper().replace("/", "")
        candles = self.provider.fetch_ohlcv(normalized, timeframe, limit)
        mark = self.provider.fetch_mark_price(normalized)
        metrics = self.provider.fetch_current_derivatives_metrics(normalized)

        if mark.get("symbol") != normalized or metrics.get("symbol") != normalized:
            raise ValueError("Bybit snapshot sources returned mismatched symbols")
        if mark.get("source") != self.provider.name or metrics.get("source") != self.provider.name:
            raise ValueError("Bybit snapshot provenance mismatch")

        mark_ts = datetime.fromisoformat(str(mark["timestamp"]))
        metrics_ts = datetime.fromisoformat(str(metrics["timestamp"]))
        if abs((mark_ts - metrics_ts).total_seconds()) > 10:
            raise ValueError("Bybit mark and derivatives metrics timestamps diverge")

        observed_at = min(mark_ts, metrics_ts)
        # Risk tiers are required context for position sizing and liquidation
        # estimates. Never silently replace a failed exchange lookup with a
        # configured/manual tier.
        raw_tiers = self.provider.fetch_position_tiers(normalized)
        tiers_fetched_at = datetime.now(UTC)
        risk_tiers = tuple(
            FuturesRiskTier(
                tier=int(row["tier"]),
                min_notional=Decimal(str(row["min_notional"])),
                max_notional=Decimal(str(row["max_notional"])),
                maintenance_margin_rate=Decimal(str(row["maintenance_margin_rate"])),
                max_leverage=Decimal(str(row["max_leverage"])),
                source=str(row["source"]),
                initial_margin_rate=Decimal(str(row["initial_margin_rate"])),
                maintenance_margin_deduction=Decimal(str(row["maintenance_margin_deduction"])),
                maintenance_margin_deduction_verified=bool(row.get("maintenance_margin_deduction_verified", True)),
            )
            for row in raw_tiers
        )
        if not risk_tiers:
            raise ValueError("Bybit returned no usable risk tiers; futures snapshot is incomplete")
        snapshot = FuturesSnapshot(
            provider=self.provider.name,
            symbol=normalized,
            contract_id=normalized,
            observed_at=observed_at,
            candles=tuple(candles),
            mark_price=Decimal(str(mark["mark_price"])),
            index_price=Decimal(str(mark["index_price"])),
            funding_rate=Decimal(str(metrics["funding_rate"])),
            open_interest=Decimal(str(metrics["open_interest"])),
            risk_tiers=risk_tiers,
            risk_tiers_fetched_at=tiers_fetched_at,
            received_at=datetime.now(UTC),
        )
        interval_seconds = {
            "1m": 60, "3m": 180, "5m": 300, "15m": 900,
            "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400,
            "6h": 21600, "12h": 43200, "1d": 86400, "1w": 604800,
        }.get(timeframe)
        if interval_seconds is None:
            raise ValueError(f"Unsupported timeframe for snapshot: {timeframe}")
        FuturesSnapshotGate(
            max_snapshot_age_seconds=30,
            max_candle_age_seconds=max(120, interval_seconds * 2),
        ).validate(snapshot)
        return snapshot
