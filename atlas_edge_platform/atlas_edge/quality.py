import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class QualityResult:
    accepted: bool
    pit_eligible: bool
    reasons: tuple[str, ...]
    pit_reasons: tuple[str, ...] = ()


def parse_utc(value):
    if not isinstance(value, str):
        raise TypeError("timestamp_must_be_string")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("timezone_required")
    return dt.astimezone(UTC)


def _pit_lineage_reasons(event):
    reasons = []
    raw_hash = getattr(event, "raw_payload_hash", None)
    if not isinstance(raw_hash, str) or not _SHA256_RE.fullmatch(raw_hash):
        reasons.append("MISSING_OR_INVALID_RAW_PAYLOAD_HASH")

    evidence_id = getattr(event, "clock_authority_evidence_id", None)
    if not isinstance(evidence_id, str) or not _SHA256_RE.fullmatch(evidence_id):
        reasons.append("MISSING_OR_INVALID_CLOCK_AUTHORITY_EVIDENCE_ID")

    try:
        payload = json.loads(event.payload_json)
        evidence = payload.get("_clock_authority_evidence") if isinstance(payload, dict) else None
        if not isinstance(evidence, dict):
            raise TypeError("clock_evidence_missing")
        canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        expected_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if evidence_id != expected_id:
            reasons.append("CLOCK_AUTHORITY_EVIDENCE_ID_MISMATCH")
        if evidence.get("schema") != "atlas.clock-authority.evidence.v1":
            reasons.append("CLOCK_AUTHORITY_EVIDENCE_SCHEMA_INVALID")
        if evidence.get("trusted") is not True:
            reasons.append("CLOCK_AUTHORITY_UNTRUSTED")
        if evidence.get("clock_source") != "chrony":
            reasons.append("CLOCK_AUTHORITY_SOURCE_UNTRUSTED")
        if evidence.get("leap_status") != "Normal":
            reasons.append("CLOCK_AUTHORITY_LEAP_STATUS_INVALID")
        if not evidence.get("selected_source"):
            reasons.append("CLOCK_AUTHORITY_SOURCE_NOT_SELECTED")
        for digest_field in ("tracking_output_sha256", "sources_output_sha256"):
            digest = evidence.get(digest_field)
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                reasons.append("CLOCK_AUTHORITY_OUTPUT_DIGEST_INVALID")
        try:
            if int(evidence.get("stratum") or 0) <= 0:
                reasons.append("CLOCK_AUTHORITY_STRATUM_INVALID")
        except (TypeError, ValueError):
            reasons.append("CLOCK_AUTHORITY_STRATUM_INVALID")
        captured_at = parse_utc(evidence.get("captured_at_utc"))
        received_at = parse_utc(event.received_at)
        evidence_age_seconds = (received_at - captured_at).total_seconds()
        if evidence_age_seconds < -1 or evidence_age_seconds > 120:
            reasons.append("CLOCK_AUTHORITY_EVIDENCE_STALE")
        timestamp_metadata = payload.get("_timestamp_metadata", {})
        if isinstance(timestamp_metadata, dict):
            if timestamp_metadata.get("clock_authority_evidence_id") != evidence_id:
                reasons.append("CLOCK_AUTHORITY_METADATA_ID_MISMATCH")
            if timestamp_metadata.get("clock_authority_trusted") is not True:
                reasons.append("CLOCK_AUTHORITY_METADATA_UNTRUSTED")
            if timestamp_metadata.get("clock_authority_source") != evidence.get("clock_source"):
                reasons.append("CLOCK_AUTHORITY_METADATA_SOURCE_MISMATCH")
            try:
                if int(timestamp_metadata.get("clock_authority_monotonic_ns") or 0) <= 0:
                    reasons.append("CLOCK_AUTHORITY_MONOTONIC_SAMPLE_INVALID")
            except (TypeError, ValueError):
                reasons.append("CLOCK_AUTHORITY_MONOTONIC_SAMPLE_INVALID")
    except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
        reasons.append("INVALID_CLOCK_AUTHORITY_EVIDENCE")

    return tuple(dict.fromkeys(reasons))


def validate_event(event, now=None, max_age_ms=5000, allow_backfill_as_pit=False):
    reasons = []
    try:
        received = parse_utc(event.received_at)
        available = parse_utc(event.available_at)
        observed = parse_utc(event.observed_at)
    except (ValueError, TypeError, AttributeError):
        return QualityResult(False, False, ("INVALID_OR_NAIVE_TIMESTAMP",), ())

    ref = now or datetime.now(UTC)
    if ref.tzinfo is None or ref.utcoffset() is None:
        return QualityResult(False, False, ("INVALID_REFERENCE_CLOCK",), ())
    ref = ref.astimezone(UTC)

    # observed_at is the matching-engine/event clock; available_at is when
    # the venue made that state/message available; received_at is local receipt.
    # Network latency normally means available_at <= received_at.
    tolerance = timedelta(milliseconds=1000)
    if observed > received + tolerance:
        reasons.append("OBSERVED_AFTER_RECEIVED")
    if available < observed - tolerance:
        reasons.append("AVAILABLE_BEFORE_OBSERVED")
    if available > received + tolerance:
        reasons.append("AVAILABLE_AFTER_RECEIVED")
    if observed > ref + tolerance:
        reasons.append("OBSERVED_IN_FUTURE")
    if available > ref + tolerance:
        reasons.append("AVAILABLE_IN_FUTURE")

    if not event.venue or not event.symbol or not event.source:
        reasons.append("MISSING_IDENTITY_OR_LINEAGE")
    if event.exchange_ts_ms is None:
        reasons.append("MISSING_EXCHANGE_TIMESTAMP")
    else:
        try:
            datetime.fromtimestamp(event.exchange_ts_ms / 1000, tz=UTC)
        except (OverflowError, OSError, ValueError):
            reasons.append("INVALID_EXCHANGE_TIMESTAMP")

    available_age_ms = (ref - available).total_seconds() * 1000
    if available_age_ms < -1000:
        reasons.append("AVAILABLE_IN_FUTURE")
    elif available_age_ms > max_age_ms:
        reasons.append("STALE_EVENT")

    if str(event.kind) == "TICKER":
        try:
            payload = json.loads(event.payload_json)
            for field in ("last_price", "bid_price", "ask_price", "mark_price", "index_price"):
                value = payload.get(field)
                if value is not None:
                    number = Decimal(str(value))
                    if not number.is_finite() or number <= 0:
                        reasons.append("INVALID_TICKER_" + field.upper())
            bid = payload.get("bid_price")
            ask = payload.get("ask_price")
            if bid is not None and ask is not None and Decimal(str(bid)) > Decimal(str(ask)):
                reasons.append("CROSSED_TICKER")
        except (ValueError, TypeError, InvalidOperation, json.JSONDecodeError):
            reasons.append("INVALID_TICKER_PAYLOAD")

    if event.is_backfill and not allow_backfill_as_pit:
        reasons.append("BACKFILL_NOT_PIT")

    pit_reasons = _pit_lineage_reasons(event)
    return QualityResult(
        accepted=not reasons,
        pit_eligible=not reasons and not pit_reasons,
        reasons=tuple(reasons),
        pit_reasons=pit_reasons,
    )
