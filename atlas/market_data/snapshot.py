"""Unified, fail-closed futures market snapshot contract.

This model is provider-neutral. It does not fetch data or trade; providers must
assemble a coherent snapshot and preserve source/timestamp provenance.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.market_data.base import OHLCV


@dataclass(frozen=True, slots=True)
class FuturesRiskTier:
    tier: int
    min_notional: Decimal
    max_notional: Decimal
    maintenance_margin_rate: Decimal
    max_leverage: Decimal
    source: str
    initial_margin_rate: Decimal | None = None
    maintenance_margin_deduction: Decimal = Decimal("0")
    maintenance_margin_deduction_verified: bool = True


@dataclass(frozen=True, slots=True)
class FuturesSnapshot:
    provider: str
    symbol: str
    contract_id: str
    observed_at: datetime
    candles: tuple[OHLCV, ...]
    mark_price: Decimal
    index_price: Decimal
    funding_rate: Decimal
    open_interest: Decimal
    risk_tiers: tuple[FuturesRiskTier, ...] = ()
    risk_tiers_fetched_at: datetime | None = None
    # Time Atlas finished receiving the complete provider bundle. None is
    # retained for legacy fixtures; production assemblers always populate it.
    received_at: datetime | None = None


class FuturesSnapshotError(ValueError):
    """Snapshot is incomplete, inconsistent, or stale and must not be analyzed."""


class FuturesSnapshotGate:
    """Validate the minimum coherent futures context before analysis."""

    def __init__(
        self,
        *,
        max_snapshot_age_seconds: int = 30,
        max_candle_age_seconds: int = 120,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_snapshot_age_seconds <= 0 or max_candle_age_seconds <= 0:
            raise ValueError("age limits must be positive")
        self.max_snapshot_age_seconds = max_snapshot_age_seconds
        self.max_candle_age_seconds = max_candle_age_seconds
        self.clock = clock or (lambda: datetime.now(UTC))

    @staticmethod
    def _utc(value: datetime, label: str) -> datetime:
        if value.tzinfo is None:
            raise FuturesSnapshotError(f"{label} must be timezone-aware")
        return value.astimezone(UTC)

    def validate(self, snapshot: FuturesSnapshot) -> FuturesSnapshot:
        now = self._utc(self.clock(), "clock")
        provider = snapshot.provider.strip().lower()
        symbol = snapshot.symbol.strip().upper().replace("/", "")
        contract_id = snapshot.contract_id.strip()
        if not provider or not symbol or not contract_id:
            raise FuturesSnapshotError("provider, symbol and contract_id are required")
        observed = self._utc(snapshot.observed_at, "observed_at")
        if snapshot.received_at is not None:
            received = self._utc(snapshot.received_at, "received_at")
            receive_age = (now - received).total_seconds()
            source_to_receive = (received - observed).total_seconds()
            if receive_age < -5 or receive_age > self.max_snapshot_age_seconds:
                raise FuturesSnapshotError(f"snapshot receive time stale or future-dated: age={receive_age:.1f}s")
            if source_to_receive < -5:
                raise FuturesSnapshotError("snapshot receive time precedes source observation")
        age = (now - observed).total_seconds()
        if age < -5 or age > self.max_snapshot_age_seconds:
            raise FuturesSnapshotError(f"snapshot stale or future-dated: age={age:.1f}s")
        prices = (snapshot.mark_price, snapshot.index_price)
        if any(not v.is_finite() or v <= 0 for v in prices):
            raise FuturesSnapshotError("mark/index prices must be finite and positive")
        if not snapshot.funding_rate.is_finite():
            raise FuturesSnapshotError("funding rate must be finite")
        if not snapshot.open_interest.is_finite() or snapshot.open_interest < 0:
            raise FuturesSnapshotError("open interest must be finite and non-negative")
        if not snapshot.candles:
            raise FuturesSnapshotError("OHLCV candles are required")
        seen: set[datetime] = set()
        last_ts: datetime | None = None
        timeframe: str | None = None
        for candle in snapshot.candles:
            ts = self._utc(candle.timestamp, "candle timestamp")
            if ts in seen:
                raise FuturesSnapshotError("duplicate candle timestamp")
            seen.add(ts)
            if ts > now + timedelta(seconds=5):
                raise FuturesSnapshotError("future-dated candle")
            if candle.symbol.strip().upper().replace("/", "") != symbol:
                raise FuturesSnapshotError("candle symbol does not match snapshot")
            if candle.source.strip().lower() != provider:
                raise FuturesSnapshotError("candle source does not match snapshot provider")
            if not candle.timeframe.strip():
                raise FuturesSnapshotError("candle timeframe is required")
            if timeframe is None:
                timeframe = candle.timeframe
            elif candle.timeframe != timeframe:
                raise FuturesSnapshotError("mixed candle timeframes in snapshot")
            if last_ts is not None and ts <= last_ts:
                raise FuturesSnapshotError("candles must be ordered oldest to newest")
            vals = (candle.open, candle.high, candle.low, candle.close, candle.volume)
            if any(not v.is_finite() or v < 0 for v in vals):
                raise FuturesSnapshotError("invalid OHLCV numeric value")
            if min(candle.open, candle.high, candle.low, candle.close) <= 0:
                raise FuturesSnapshotError("candle prices must be positive")
            if candle.high < max(candle.open, candle.close, candle.low) or candle.low > min(
                candle.open, candle.close, candle.high
            ):
                raise FuturesSnapshotError("inconsistent OHLC bounds")
            last_ts = ts if last_ts is None or ts > last_ts else last_ts
        if last_ts is None or (now - last_ts).total_seconds() > self.max_candle_age_seconds:
            raise FuturesSnapshotError("latest candle is stale")
        import re
        match = re.fullmatch(r"([1-9][0-9]*)(m|h|d|w)", str(timeframe or "").lower())
        if match and len(snapshot.candles) > 1:
            interval = int(match.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[match.group(2)]
            ordered_times = [self._utc(item.timestamp, "candle timestamp") for item in snapshot.candles]
            for left, right in zip(ordered_times, ordered_times[1:]):
                gap = (right - left).total_seconds()
                if gap > interval * 1.5:
                    raise FuturesSnapshotError(f"missing candle interval: gap={gap:.1f}s expected={interval}s")
                if gap < interval * 0.5:
                    raise FuturesSnapshotError(f"misaligned candle interval: gap={gap:.1f}s expected={interval}s")
        tier_ids: set[int] = set()
        previous_max: Decimal | None = None
        if snapshot.risk_tiers and snapshot.risk_tiers_fetched_at is None:
            raise FuturesSnapshotError("risk-tier retrieval timestamp is required")
        if snapshot.risk_tiers_fetched_at is not None:
            tier_time = self._utc(snapshot.risk_tiers_fetched_at, "risk_tiers_fetched_at")
            tier_age = (now - tier_time).total_seconds()
            if tier_age < -5 or tier_age > 900:
                raise FuturesSnapshotError("risk-tier data is stale or future-dated")
        for tier in snapshot.risk_tiers:
            if tier.tier <= 0 or tier.tier in tier_ids:
                raise FuturesSnapshotError("risk tier IDs must be positive and unique")
            tier_ids.add(tier.tier)
            numeric = (
                tier.min_notional,
                tier.max_notional,
                tier.maintenance_margin_rate,
                tier.max_leverage,
                tier.maintenance_margin_deduction,
            )
            if tier.initial_margin_rate is not None:
                numeric += (tier.initial_margin_rate,)
            if any(not v.is_finite() for v in numeric):
                raise FuturesSnapshotError("risk tier values must be finite")
            if tier.min_notional < 0 or tier.max_notional <= tier.min_notional:
                raise FuturesSnapshotError("invalid risk tier notional bounds")
            if not Decimal("0") < tier.maintenance_margin_rate < Decimal("1"):
                raise FuturesSnapshotError("invalid maintenance margin rate")
            if tier.max_leverage <= 0 or not tier.source.strip():
                raise FuturesSnapshotError("invalid leverage or missing tier source")
            if tier.maintenance_margin_deduction < 0:
                raise FuturesSnapshotError("maintenance-margin deduction cannot be negative")
            if not isinstance(tier.maintenance_margin_deduction_verified, bool):
                raise FuturesSnapshotError("maintenance-margin deduction verification flag must be boolean")
            if tier.initial_margin_rate is not None and not Decimal("0") < tier.initial_margin_rate <= Decimal("1"):
                raise FuturesSnapshotError("invalid initial margin rate")
            if previous_max is not None and tier.min_notional < previous_max:
                raise FuturesSnapshotError("risk tiers overlap or are unordered")
            previous_max = tier.max_notional
        return snapshot


@dataclass(frozen=True, slots=True)
class UnifiedMarketSnapshot:
    """Coherent same-provider, same-contract snapshot spanning timeframes."""

    market_snapshot_id: str
    provider: str
    symbol: str
    contract_id: str
    snapshots: tuple[FuturesSnapshot, ...]
    captured_at: datetime

    def by_timeframe(self) -> dict[str, FuturesSnapshot]:
        return {item.candles[-1].timeframe: item for item in self.snapshots}


class MultiTimeframeSnapshotGate:
    """Build a stable provenance ID and reject incoherent multi-TF bundles."""

    def __init__(
        self,
        *,
        max_observation_skew_seconds: int = 15,
        snapshot_gate: FuturesSnapshotGate | None = None,
    ) -> None:
        if max_observation_skew_seconds < 0:
            raise ValueError("max observation skew cannot be negative")
        self.max_observation_skew_seconds = max_observation_skew_seconds
        self.snapshot_gate = snapshot_gate or FuturesSnapshotGate()

    def validate(self, snapshots: tuple[FuturesSnapshot, ...] | list[FuturesSnapshot]) -> UnifiedMarketSnapshot:
        import hashlib

        items = tuple(self.snapshot_gate.validate(item) for item in snapshots)
        if len(items) < 2:
            raise FuturesSnapshotError("at least two timeframes are required for MTF snapshot")
        providers = {item.provider.strip().lower() for item in items}
        symbols = {item.symbol.strip().upper().replace("/", "") for item in items}
        contracts = {item.contract_id.strip() for item in items}
        timeframes = [item.candles[-1].timeframe for item in items]
        if len(providers) != 1 or len(symbols) != 1 or len(contracts) != 1:
            raise FuturesSnapshotError("MTF snapshots must share provider, symbol and contract")
        if len(set(timeframes)) != len(timeframes):
            raise FuturesSnapshotError("duplicate timeframe in MTF snapshot")
        observed = [self.snapshot_gate._utc(item.observed_at, "observed_at") for item in items]
        skew = (max(observed) - min(observed)).total_seconds()
        if skew > self.max_observation_skew_seconds:
            raise FuturesSnapshotError(f"MTF observation skew exceeds limit: {skew:.1f}s")
        ordered = tuple(sorted(items, key=lambda item: item.candles[-1].timeframe))
        canonical = "|".join(
            f"{item.provider.lower()}:{item.symbol.upper()}:{item.contract_id}:"
            f"{item.candles[-1].timeframe}:{item.candles[-1].timestamp.astimezone(UTC).isoformat()}"
            for item in ordered
        )
        snapshot_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
        return UnifiedMarketSnapshot(
            market_snapshot_id=snapshot_id,
            provider=next(iter(providers)),
            symbol=next(iter(symbols)),
            contract_id=next(iter(contracts)),
            snapshots=ordered,
            captured_at=max(observed),
        )


@dataclass(frozen=True, slots=True)
class FuturesSnapshotRouteResult:
    """One validated, indivisible provider snapshot plus failover diagnostics."""

    snapshot: FuturesSnapshot
    routed_at: datetime
    attempts: tuple[str, ...] = ()


class FuturesSnapshotRouterError(RuntimeError):
    """No provider produced a complete, validated futures risk snapshot."""


class FuturesSnapshotRouter:
    """Fail over whole snapshots; never combine fields across exchanges.

    Assemblers must expose ``provider.name`` and ``fetch(symbol, timeframe, limit)``.
    The router intentionally validates a complete snapshot before accepting it.
    """

    def __init__(
        self,
        assemblers,
        *,
        snapshot_gate: FuturesSnapshotGate | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.assemblers = tuple(assemblers)
        if not self.assemblers:
            raise ValueError("At least one snapshot assembler is required")
        names = []
        for assembler in self.assemblers:
            provider = getattr(assembler, "provider", None)
            name = str(getattr(provider, "name", "")).strip().lower()
            if not name or not callable(getattr(assembler, "fetch", None)):
                raise ValueError("Each assembler must expose provider.name and fetch()")
            names.append(name)
        if len(names) != len(set(names)):
            raise ValueError("Snapshot assembler provider names must be unique")
        self.snapshot_gate = snapshot_gate
        self.clock = clock or (lambda: datetime.now(UTC))

    @staticmethod
    def _canonical(value: str) -> str:
        return str(value).strip().upper().replace("/", "").replace("-", "").removesuffix("SWAP")

    def fetch(self, symbol: str, timeframe: str, limit: int = 200) -> FuturesSnapshotRouteResult:
        if not symbol.strip() or not timeframe:
            raise ValueError("symbol and timeframe are required")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer from 1 to 1000")
        expected = self._canonical(symbol)
        import re
        match = re.fullmatch(r"([1-9][0-9]*)(m|h|d|w)", timeframe.strip().lower())
        interval_seconds = (
            int(match.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[match.group(2)]
            if match else 0
        )
        gate = self.snapshot_gate or FuturesSnapshotGate(
            max_snapshot_age_seconds=30,
            max_candle_age_seconds=max(120, interval_seconds * 2),
            clock=self.clock,
        )
        errors: list[str] = []
        for assembler in self.assemblers:
            name = str(assembler.provider.name).strip().lower()
            try:
                candidate = assembler.fetch(symbol, timeframe, limit)
                validated = gate.validate(candidate)
                if validated.provider.strip().lower() != name:
                    raise FuturesSnapshotError("snapshot provider does not match assembler")
                if self._canonical(validated.symbol) != expected:
                    raise FuturesSnapshotError("snapshot symbol does not match request")
                if self._canonical(validated.contract_id) != expected:
                    raise FuturesSnapshotError("snapshot contract identity does not match request")
                if any(c.timeframe != timeframe for c in validated.candles):
                    raise FuturesSnapshotError("snapshot timeframe does not match request")
                return FuturesSnapshotRouteResult(
                    snapshot=validated, routed_at=gate._utc(self.clock(), "clock"),
                    attempts=tuple(errors),
                )
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:240]}")
        raise FuturesSnapshotRouterError(
            "No coherent futures risk snapshot: " + " | ".join(errors)
        )
