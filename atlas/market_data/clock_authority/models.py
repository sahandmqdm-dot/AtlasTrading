"""Typed, validated clock source metadata and observations."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import UTC, datetime


@dataclass(frozen=True, slots=True)
class ClockSource:
    source_id: str
    protocol: str
    endpoint: str
    independence_group: str
    trust_class: str = "SECONDARY"
    enabled: bool = True
    timeout_seconds: float = 3.0
    independence_verified: bool = False

    def __post_init__(self) -> None:
        if not all(
            isinstance(v, str) and v.strip()
            for v in (
                self.source_id,
                self.protocol,
                self.endpoint,
                self.independence_group,
                self.trust_class,
            )
        ):
            raise ValueError("clock source identity fields must be non-empty")
        if self.protocol not in {"NTP", "HTTPS", "EXCHANGE"}:
            raise ValueError("unsupported clock source protocol")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")


@dataclass(frozen=True, slots=True)
class ClockObservation:
    source_id: str
    protocol: str
    independence_group: str
    observed_at: str
    offset_ms: float
    round_trip_ms: float
    uncertainty_ms: float
    stratum: int | None = None
    status: str = "MEASURED"
    error_code: str | None = None
    independence_verified: bool = False
    sample_count: int = 1
    sample_spread_ms: float = 0.0
    received_at: str | None = None
    available_at: str | None = None

    def __post_init__(self) -> None:
        if not all(
            isinstance(v, str) and v.strip()
            for v in (
                self.source_id,
                self.protocol,
                self.independence_group,
                self.observed_at,
                self.status,
            )
        ):
            raise ValueError("observation identity and time fields are required")
        try:
            stamp = datetime.fromisoformat(self.observed_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("observed_at must be ISO-8601") from exc
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        for field_name in ("received_at", "available_at"):
            value = getattr(self, field_name)
            if value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty ISO-8601 timestamp")
            try:
                field_stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"{field_name} must be ISO-8601") from exc
            if field_stamp.tzinfo is None or field_stamp.utcoffset() is None:
                raise ValueError(f"{field_name} must be timezone-aware")
        for value in (
            self.offset_ms,
            self.round_trip_ms,
            self.uncertainty_ms,
            self.sample_spread_ms,
        ):
            if isinstance(value, bool) or not math.isfinite(float(value)):
                raise ValueError("clock metrics must be finite numbers")
        if self.round_trip_ms < 0 or self.uncertainty_ms < 0 or self.sample_spread_ms < 0:
            raise ValueError("RTT, uncertainty and sample spread cannot be negative")
        if (
            isinstance(self.sample_count, bool)
            or not isinstance(self.sample_count, int)
            or self.sample_count < 1
        ):
            raise ValueError("sample_count must be a positive integer")
        if self.uncertainty_ms + 0.001 < self.round_trip_ms / 2:
            raise ValueError("uncertainty cannot be lower than RTT/2")
        if self.protocol == "NTP" and (self.stratum is None or not 1 <= self.stratum <= 15):
            raise ValueError("NTP stratum must be between 1 and 15")

    def as_record(self) -> dict:
        record = asdict(self)
        for field_name in ("observed_at", "received_at", "available_at"):
            value = getattr(self, field_name)
            if value is not None:
                record[field_name] = (
                    datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).isoformat()
                )
        return record
