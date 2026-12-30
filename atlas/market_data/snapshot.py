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

_TIMEFRAME_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600, "12h": 43200,
    "1d": 86400, "1w": 604800,
}

# Positive allowlist: new timestamp semantics remain non-PIT until explicitly
# reviewed and covered by provider-specific conformance tests.
_PIT_SOURCE_TIMESTAMP_KINDS = frozenset({
    "source_row_timestamp",
    "provider_event_time",
})


@dataclass(frozen=True, slots=True)
class FuturesRiskTier:
    tier: int
    min_notional: Decimal
    max_notional: Decimal
    maintenance_margin_rate: Decimal
    max_leverage: Decimal
    source: str
    maintenance_margin_deduction: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class FundingObservation:
    """One realized funding settlement with settlement and receipt clocks separated."""

    provider: str
    symbol: str
    rate: Decimal
    observed_at: datetime
    received_at: datetime
    source_event_id: str
    timestamp_precision: str
    raw_payload_hash: str
    response_observed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class RiskTierSnapshot:
    """Risk-tier configuration; observed_at stays None unless provider supplies it."""

    provider: str
    symbol: str
    tiers: tuple[FuturesRiskTier, ...]
    observed_at: datetime | None
    received_at: datetime
    source_event_id: str | None
    raw_payload_hash: str
    endpoint: str


@dataclass(frozen=True, slots=True)
class FieldProvenance:
    """Response lineage for one snapshot field; missing clocks stay explicitly None."""

    field_key: str
    provider: str
    source_event_id: str | None
    observed_at: datetime | None
    available_at: datetime | None
    received_at: datetime | None
    timestamp_precision: str | None
    raw_payload_hash: str | None
    source_timestamp_kind: str | None

    @property
    def pit_eligible(self) -> bool:
        timestamp_kind = (self.source_timestamp_kind or "").strip().lower()
        return bool(
            self.field_key.strip()
            and self.provider.strip()
            and self.source_event_id
            and self.source_event_id.strip()
            and self.observed_at is not None
            and self.available_at is not None
            and self.received_at is not None
            and self.timestamp_precision
            and self.timestamp_precision.strip()
            and self.raw_payload_hash
            and self.raw_payload_hash.strip()
            and timestamp_kind in _PIT_SOURCE_TIMESTAMP_KINDS
        )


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
    # Canonical exports currently accept base-asset OI only; unknown/contract units fail closed.
    open_interest_unit: str | None = None
    risk_tiers: tuple[FuturesRiskTier, ...] = ()
    # Provider observation time is optional: never substitute local fetch time.
    risk_tiers_observed_at: datetime | None = None
    # Local receive time is operational metadata, not proof of historical availability.
    risk_tiers_received_at: datetime | None = None
    # Per-field response lineage; aggregate snapshot time is not field provenance.
    field_provenance: tuple[FieldProvenance, ...] = ()

    @property
    def risk_tiers_pit_eligible(self) -> bool:
        return bool(self.risk_tiers) and self.risk_tiers_observed_at is not None


class FuturesSnapshotError(ValueError):
    """Snapshot is incomplete, inconsistent, or stale and must not be analyzed."""


class FuturesSnapshotGate:
    """Validate the minimum coherent futures context before analysis."""

    def __init__(
        self,
        *,
        max_snapshot_age_seconds: int = 30,
        max_candle_age_seconds: int = 120,
        max_risk_tier_age_seconds: int = 900,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if (
            max_snapshot_age_seconds <= 0
            or max_candle_age_seconds <= 0
            or max_risk_tier_age_seconds <= 0
        ):
            raise ValueError("age limits must be positive")
        self.max_snapshot_age_seconds = max_snapshot_age_seconds
        self.max_candle_age_seconds = max_candle_age_seconds
        self.max_risk_tier_age_seconds = max_risk_tier_age_seconds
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
        interval_seconds = _TIMEFRAME_SECONDS.get(timeframe or "")
        if interval_seconds is None:
            raise FuturesSnapshotError(f"unsupported candle timeframe: {timeframe}")
        if last_ts is None:
            raise FuturesSnapshotError("latest candle timestamp is missing")

        # Exchange OHLCV timestamps identify the candle OPEN, not its close.
        # Freshness must be measured from the end of the interval; otherwise a
        # newly closed 1m candle is already ~60s old at first observation.
        latest_close_at = last_ts + timedelta(seconds=interval_seconds)
        close_age_seconds = (now - latest_close_at).total_seconds()
        if close_age_seconds < -5:
            raise FuturesSnapshotError("latest candle is not closed")
        if close_age_seconds > self.max_candle_age_seconds:
            raise FuturesSnapshotError("latest candle is stale")
        if snapshot.risk_tiers:
            # Validate receipt freshness for present-day operational use, but do not
            # mislabel receipt time as provider observation time/PIT availability.
            received_at = snapshot.risk_tiers_received_at
            if (
                received_at is None
                or received_at.tzinfo is None
                or received_at.utcoffset() is None
            ):
                raise FuturesSnapshotError(
                    "risk-tier receive/observation timestamp is missing or timezone-naive"
                )
            receipt_age = (now - received_at.astimezone(UTC)).total_seconds()
            if receipt_age < -5 or receipt_age > self.max_risk_tier_age_seconds:
                raise FuturesSnapshotError("risk-tier metadata is stale or future-dated")
            tier_time = snapshot.risk_tiers_observed_at
            if tier_time is not None:
                if tier_time.tzinfo is None or tier_time.utcoffset() is None:
                    raise FuturesSnapshotError("risk-tier observed_at must be timezone-aware")
                tier_age = (now - tier_time.astimezone(UTC)).total_seconds()
                if tier_age < -5 or tier_age > self.max_risk_tier_age_seconds:
                    raise FuturesSnapshotError("risk-tier observation is stale or future-dated")
        tier_ids: set[int] = set()
        previous_max: Decimal | None = None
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
            if any(not v.is_finite() for v in numeric):
                raise FuturesSnapshotError("risk tier values must be finite")
            if tier.min_notional < 0 or tier.max_notional <= tier.min_notional:
                raise FuturesSnapshotError("invalid risk tier notional bounds")
            if not Decimal("0") < tier.maintenance_margin_rate < Decimal("1"):
                raise FuturesSnapshotError("invalid maintenance margin rate")
            if (
                tier.max_leverage <= 0
                or tier.maintenance_margin_deduction < 0
                or not tier.source.strip()
            ):
                raise FuturesSnapshotError("invalid leverage, deduction or missing tier source")
            if previous_max is not None and tier.min_notional < previous_max:
                raise FuturesSnapshotError("risk tiers overlap or are unordered")
            previous_max = tier.max_notional
        return snapshot
