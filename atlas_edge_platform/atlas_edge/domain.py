import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path

from .clock import ClockAuthority

_CLOCK_AUTHORITY = ClockAuthority()


class MarketType(StrEnum):
    SPOT = "SPOT"
    MARGIN = "MARGIN"
    PERPETUAL = "PERPETUAL"
    UNKNOWN = "UNKNOWN"


class EventKind(StrEnum):
    ORDERBOOK = "ORDERBOOK"
    TRADE = "TRADE"
    TRADE_AGGREGATE = "TRADE_AGGREGATE"
    CANDLE = "CANDLE"
    TICKER = "TICKER"
    INSTRUMENT = "INSTRUMENT"


def utc_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def normalize_timestamp(value, field):
    """Require an explicit offset and persist a canonical UTC ISO-8601 value."""
    if value is None or not str(value).strip():
        raise ValueError(f"INVALID_TIMESTAMP:{field}")
    try:
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"INVALID_TIMESTAMP:{field}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"TIMEZONE_UNKNOWN:{field}")
    return parsed.astimezone(UTC).isoformat()


def host_timezone_name():
    """Return the host's configured timezone label without changing system time."""
    try:
        value = Path("/etc/timezone").read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        pass
    return os.environ.get("TZ") or (time.tzname[0] if time.tzname else "UNKNOWN")


def clock_sync_status(sample=None):
    """Return the cached, fail-closed ClockAuthority status without I/O."""
    sample = sample or _CLOCK_AUTHORITY.sample()
    return "SYNCED_RECENTLY" if sample.trusted else "UNVERIFIED"


def decimal_string(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("invalid_decimal") from exc
    if not d.is_finite():
        raise ValueError("non_finite_decimal")
    return format(d, "f")


@dataclass(frozen=True, slots=True)
class MarketEvent:
    event_id: str
    venue: str
    symbol: str
    market_type: str
    kind: str
    exchange_ts_ms: int | None
    received_at: str
    available_at: str
    observed_at: str
    source: str
    payload_json: str
    schema_version: int = 1
    sequence: str | None = None
    snapshot_id: str | None = None
    is_backfill: bool = False
    raw_payload_hash: str | None = None
    clock_authority_evidence_id: str | None = None

    @classmethod
    def create(
        cls,
        venue,
        symbol,
        market_type,
        kind,
        payload,
        exchange_ts_ms,
        source,
        sequence=None,
        snapshot_id=None,
        is_backfill=False,
        observed_at=None,
        available_at=None,
        received_at=None,
        raw_payload=None,
        raw_payload_hash=None,
        clock_sample=None,
    ):
        raw_received = received_at if received_at is not None else utc_now()
        received = normalize_timestamp(raw_received, "received_at")

        if observed_at is not None:
            raw_observed = str(observed_at)
            observed = normalize_timestamp(observed_at, "observed_at")
            observed_source = "PROVIDER_ISO8601"
        elif exchange_ts_ms is not None:
            raw_observed = datetime.fromtimestamp(int(exchange_ts_ms) / 1000, tz=UTC).isoformat()
            observed = normalize_timestamp(raw_observed, "observed_at")
            observed_source = "EXCHANGE_EPOCH_MS"
        else:
            raw_observed = raw_received
            observed = received
            observed_source = "COLLECTOR_SYSTEM_CLOCK"

        raw_available = available_at if available_at is not None else observed
        available = normalize_timestamp(raw_available, "available_at")
        available_source = (
            "PROVIDER_AVAILABILITY" if available_at is not None else "OBSERVED_TIMESTAMP_FALLBACK"
        )

        sample = clock_sample or _CLOCK_AUTHORITY.sample()
        if raw_payload_hash is None and raw_payload is not None:
            raw_canonical = json.dumps(
                raw_payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            raw_payload_hash = hashlib.sha256(raw_canonical.encode("utf-8")).hexdigest()
        if raw_payload_hash is not None:
            raw_payload_hash = str(raw_payload_hash).strip().lower()

        metadata = {
            "timestamp_timezone": "UTC",
            "timestamp_sources": {
                "observed_at": observed_source,
                "available_at": available_source,
                "received_at": "COLLECTOR_SYSTEM_CLOCK",
            },
            "host_timezone": host_timezone_name(),
            "clock_source": "system_clock",
            "clock_sync_status": clock_sync_status(sample),
            "clock_authority_evidence_id": sample.evidence_id,
            "clock_authority_trusted": bool(sample.trusted),
            "clock_authority_source": sample.source,
            "clock_authority_monotonic_ns": sample.monotonic_ns,
            "raw_timestamps": {
                "observed_at": raw_observed,
                "available_at": str(raw_available),
                "received_at": str(raw_received),
            },
        }

        # Keep the original payload fields intact; metadata is an additive,
        # reserved field. Event identity deliberately excludes runtime metadata
        # so retries remain idempotent.
        identity_body = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        if isinstance(payload, dict):
            stored_payload = dict(payload)
            stored_payload["_timestamp_metadata"] = metadata
            stored_payload["_clock_authority_evidence"] = sample.evidence
        else:
            stored_payload = {
                "_source_payload": payload,
                "_timestamp_metadata": metadata,
                "_clock_authority_evidence": sample.evidence,
            }
        body = json.dumps(stored_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        identity = "|".join(
            (venue, symbol, str(kind), str(exchange_ts_ms), str(sequence), identity_body)
        )
        event_id = hashlib.sha256(identity.encode()).hexdigest()
        return cls(
            event_id,
            venue,
            symbol,
            str(market_type),
            str(kind),
            exchange_ts_ms,
            received,
            available,
            observed,
            source,
            body,
            1,
            sequence,
            snapshot_id,
            is_backfill,
            raw_payload_hash,
            sample.evidence_id,
        )

    def as_record(self):
        return asdict(self)
