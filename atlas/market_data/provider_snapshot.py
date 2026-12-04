"""Provider-specific, read-only assembly for coherent USDT linear snapshots."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.market_data.okx import OKXMarketDataProvider
from atlas.market_data.snapshot import (
    FuturesRiskTier,
    FuturesSnapshot,
    FuturesSnapshotGate,
)


def _decimal(value, field: str, *, positive: bool = False) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"invalid {field}") from exc
    if not result.is_finite() or (positive and result <= 0):
        raise ValueError(f"invalid {field}")
    return result


def _utc_timestamp(value, field: str) -> datetime:
    if isinstance(value, datetime):
        result = value
    else:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError(f"{field} must be timezone-aware")
    return result.astimezone(UTC)


def _completed_candles(candles, timeframe: str, limit: int):
    """Reject forming candles even if a venue adapter returns them."""
    seconds = {
        "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
        "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
        "12h": 43200, "1d": 86400, "1w": 604800,
    }.get(timeframe)
    if seconds is None:
        raise ValueError(f"unsupported snapshot timeframe: {timeframe}")
    now = datetime.now(UTC)
    completed = []
    for candle in candles:
        ts = candle.timestamp
        if ts.tzinfo is None:
            raise ValueError("candle timestamp must be timezone-aware")
        if ts.astimezone(UTC).timestamp() + seconds <= now.timestamp() + 5:
            completed.append(candle)
    if not completed:
        raise ValueError("provider returned no completed candles")
    return tuple(completed[-limit:])


def _snapshot_gate(timeframe: str) -> FuturesSnapshotGate:
    seconds = {
        "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
        "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
        "12h": 43200, "1d": 86400, "1w": 604800,
    }.get(timeframe)
    if seconds is None:
        raise ValueError(f"unsupported snapshot timeframe: {timeframe}")
    return FuturesSnapshotGate(
        max_snapshot_age_seconds=30,
        max_candle_age_seconds=max(120, seconds * 2),
    )


class BitgetSnapshotAssembler:
    """Assemble Bitget USDT-FUTURES fields; never substitute another venue."""

    def __init__(self, provider: BitgetMarketDataProvider | None = None) -> None:
        self.provider = provider or BitgetMarketDataProvider()

    def fetch(self, symbol: str, timeframe: str, limit: int = 200) -> FuturesSnapshot:
        normalized = symbol.strip().upper().replace("/", "").replace("-", "")
        candles = _completed_candles(
            self.provider.fetch_ohlcv(normalized, timeframe, limit), timeframe, limit
        )
        mark = self.provider.fetch_mark_price(normalized)
        metrics = self.provider.fetch_current_derivatives_metrics(normalized)
        if mark.get("symbol") != normalized or metrics.get("symbol") != normalized:
            raise ValueError("Bitget snapshot symbol mismatch")
        if mark.get("source") != self.provider.name or metrics.get("source") != self.provider.name:
            raise ValueError("Bitget snapshot provider provenance mismatch")
        mark_ts = _utc_timestamp(mark["timestamp"], "Bitget mark timestamp")
        metrics_ts = _utc_timestamp(metrics["timestamp"], "Bitget derivatives timestamp")
        if abs((mark_ts - metrics_ts).total_seconds()) > 10:
            raise ValueError("Bitget mark and derivatives timestamps diverge")
        raw_tiers = self.provider.fetch_position_tiers(normalized)
        tiers = tuple(
            FuturesRiskTier(
                tier=int(row["tier"]),
                min_notional=_decimal(row["min_notional"], "tier min notional"),
                max_notional=_decimal(row["max_notional"], "tier max notional", positive=True),
                maintenance_margin_rate=_decimal(row["maintenance_margin_rate"], "tier MMR", positive=True),
                max_leverage=_decimal(row["max_leverage"], "tier max leverage", positive=True),
                source=str(row["source"]),
                initial_margin_rate=(
                    _decimal(row["initial_margin_rate"], "tier IMR", positive=True)
                    if row.get("initial_margin_rate") is not None else None
                ),
                maintenance_margin_deduction=_decimal(
                    row.get("maintenance_margin_deduction", 0), "tier MM deduction"
                ),
                maintenance_margin_deduction_verified=bool(
                    row.get("maintenance_margin_deduction_verified", False)
                ),
            )
            for row in raw_tiers
        )
        if not tiers:
            raise ValueError("Bitget returned no exchange risk tiers")
        snapshot = FuturesSnapshot(
            provider=self.provider.name, symbol=normalized, contract_id=normalized,
            observed_at=min(mark_ts, metrics_ts), candles=candles,
            mark_price=_decimal(mark["mark_price"], "Bitget Mark Price", positive=True),
            index_price=_decimal(mark["index_price"], "Bitget Index Price", positive=True),
            funding_rate=_decimal(metrics["funding_rate"], "Bitget funding rate"),
            open_interest=_decimal(metrics["open_interest"], "Bitget open interest"),
            risk_tiers=tiers, risk_tiers_fetched_at=datetime.now(UTC),
            received_at=datetime.now(UTC),
        )
        return _snapshot_gate(timeframe).validate(snapshot)


class OKXSnapshotAssembler:
    """Assemble OKX USDT-SWAP snapshot and convert contract tiers to USDT notionals."""

    def __init__(self, provider: OKXMarketDataProvider | None = None) -> None:
        self.provider = provider or OKXMarketDataProvider()

    def fetch(self, symbol: str, timeframe: str, limit: int = 200) -> FuturesSnapshot:
        normalized = symbol.strip().upper().replace("/", "").replace("-", "")
        instrument_id = self.provider._instrument_id(normalized)
        raw_candles = self.provider.fetch_ohlcv(normalized, timeframe, limit)
        candles = _completed_candles(
            tuple(replace(candle, symbol=normalized) for candle in raw_candles),
            timeframe, limit,
        )
        mark = self.provider.fetch_mark_price(normalized)
        metrics = self.provider.fetch_derivatives_metrics(normalized)
        if mark.get("symbol") != instrument_id or metrics.get("symbol") != instrument_id:
            raise ValueError("OKX instrument identity mismatch")
        if mark.get("source") != self.provider.name or metrics.get("source") != self.provider.name:
            raise ValueError("OKX snapshot provider provenance mismatch")
        mark_ts = _utc_timestamp(mark["timestamp"], "OKX mark timestamp")
        metrics_ts = _utc_timestamp(metrics["timestamp"], "OKX derivatives timestamp")
        if abs((mark_ts - metrics_ts).total_seconds()) > 10:
            raise ValueError("OKX mark and derivatives timestamps diverge")
        mark_price = _decimal(mark["mark_price"], "OKX Mark Price", positive=True)
        index_price = _decimal(mark["index_price"], "OKX Index Price", positive=True)
        contract_value = _decimal(
            self.provider.fetch_contract_value(normalized), "OKX contract value", positive=True
        )
        raw_tiers = self.provider.fetch_position_tiers(normalized)
        tiers = []
        for row in raw_tiers:
            # OKX maxSz/minSz are contract counts. ctVal is base-asset units
            # per contract; multiplying by Mark Price yields USDT notional.
            min_contracts = _decimal(row["min_size"], "OKX tier minimum contracts")
            max_contracts = _decimal(row["max_size"], "OKX tier maximum contracts", positive=True)
            min_notional = min_contracts * contract_value * mark_price
            max_notional = max_contracts * contract_value * mark_price
            tiers.append(FuturesRiskTier(
                tier=int(row["tier"]),
                min_notional=min_notional,
                max_notional=max_notional,
                maintenance_margin_rate=_decimal(
                    row["maintenance_margin_rate"], "OKX tier MMR", positive=True
                ),
                max_leverage=_decimal(row["max_leverage"], "OKX tier max leverage", positive=True),
                source="okx_public_position_tiers:contracts_to_usdt@mark",
                initial_margin_rate=_decimal(
                    row["initial_margin_rate"], "OKX tier IMR", positive=True
                ),
                # OKX public response does not provide an MM deduction in this
                # adapter contract; zero is explicit in the normalized source.
                maintenance_margin_deduction=Decimal("0"),
                maintenance_margin_deduction_verified=False,
            ))
        snapshot = FuturesSnapshot(
            provider=self.provider.name, symbol=normalized, contract_id=normalized,
            observed_at=min(mark_ts, metrics_ts), candles=candles,
            mark_price=mark_price, index_price=index_price,
            funding_rate=_decimal(metrics["funding_rate"], "OKX funding rate"),
            open_interest=_decimal(metrics["open_interest"], "OKX open interest"),
            risk_tiers=tuple(tiers), risk_tiers_fetched_at=datetime.now(UTC),
            received_at=datetime.now(UTC),
        )
        return _snapshot_gate(timeframe).validate(snapshot)
