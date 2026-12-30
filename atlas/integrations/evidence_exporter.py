"""Fail-closed, read-only exporter for Atlas futures snapshots.

The exporter never invents receive/availability timestamps. Callers must provide
explicit source identity and timestamp lineage for every exported payload field.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from atlas.market_data.snapshot import FuturesSnapshot

SCHEMA_VERSION = "atlas.evidence.v2"
_ALLOWED_PRECISIONS = {"s", "ms", "us", "ns"}


class EvidenceExportError(ValueError):
    """Raised when a snapshot cannot be exported with trustworthy provenance."""


@dataclass(frozen=True, slots=True)
class EvidenceProvenance:
    evidence_id: str
    key: str
    source: str
    observed_at: datetime
    available_at: datetime
    received_at: datetime
    timestamp_precision: str
    source_event_id: str | None = None
    # Explicitly distinguish exchange-issued IDs from locally composed row keys.
    source_event_id_kind: str = "DERIVED_ROW_KEY"
    source_timestamp_kind: str = "UNKNOWN"
    raw_payload_hash: str | None = None
    origin: str = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class EvidenceExport:
    schema_version: str
    snapshot_id: str
    content_hash: str
    symbol: str
    domain: str
    timeframe: str
    provider: str
    as_of: datetime
    engine_id: str
    engine_version: str
    canonical_json: str


def _utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EvidenceExportError(f"{label} must be timezone-aware")
    return value.astimezone(UTC)


def _timestamp(value: datetime) -> str:
    return _utc(value, "timestamp").isoformat(timespec="microseconds").replace("+00:00", "Z")


def _decimal(value: Decimal, label: str) -> str:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise EvidenceExportError(f"{label} must be a finite Decimal")
    return format(value, "f")


def _payload(
    snapshot: FuturesSnapshot,
    risk_tier_observation: dict[str, Any] | None = None,
    contract_spec_observation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    candles = []
    for index, candle in enumerate(snapshot.candles):
        candles.append({
            "key": f"candles[{index}]",
            "timestamp": _timestamp(candle.timestamp),
            "symbol": candle.symbol,
            "timeframe": candle.timeframe,
            "source": candle.source,
            "open": _decimal(candle.open, "candle.open"),
            "high": _decimal(candle.high, "candle.high"),
            "low": _decimal(candle.low, "candle.low"),
            "close": _decimal(candle.close, "candle.close"),
            "volume": _decimal(candle.volume, "candle.volume"),
        })
    tiers = []
    for index, tier in enumerate(snapshot.risk_tiers):
        tiers.append({
            "key": f"risk_tiers[{index}]",
            "tier": tier.tier,
            "min_notional": _decimal(tier.min_notional, "tier.min_notional"),
            "max_notional": _decimal(tier.max_notional, "tier.max_notional"),
            "maintenance_margin_rate": _decimal(
                tier.maintenance_margin_rate, "tier.maintenance_margin_rate"
            ),
            "max_leverage": _decimal(tier.max_leverage, "tier.max_leverage"),
            "maintenance_margin_deduction": _decimal(
                tier.maintenance_margin_deduction, "tier.maintenance_margin_deduction"
            ),
            "source": tier.source,
        })
    result = {
        "mark_price": _decimal(snapshot.mark_price, "mark_price"),
        "index_price": _decimal(snapshot.index_price, "index_price"),
        "funding_rate": _decimal(snapshot.funding_rate, "funding_rate"),
        "open_interest": _decimal(snapshot.open_interest, "open_interest"),
        "open_interest_unit": snapshot.open_interest_unit,
        "candles": candles,
        "risk_tiers": tiers,
    }
    if risk_tier_observation is not None:
        result["risk_tier_observation"] = risk_tier_observation
    if contract_spec_observation is not None:
        result["contract_spec_observation"] = contract_spec_observation
    return result


def export_futures_snapshot(
    snapshot: FuturesSnapshot,
    *,
    timeframe: str,
    as_of: datetime,
    provenance: tuple[EvidenceProvenance, ...],
    engine_id: str,
    engine_version: str,
    risk_tier_observation: dict[str, Any] | None = None,
    contract_spec_observation: dict[str, Any] | None = None,
) -> EvidenceExport:
    """Create deterministic content-addressed export; fail closed on missing lineage."""
    if not engine_id.strip() or not engine_version.strip():
        raise EvidenceExportError("engine_id and engine_version are required")
    if snapshot.open_interest_unit != "BASE_ASSET":
        raise EvidenceExportError(
            "open_interest_unit must be explicitly BASE_ASSET for canonical export"
        )
    if not timeframe.strip() or not snapshot.symbol.strip() or not snapshot.provider.strip():
        raise EvidenceExportError("provider, symbol and timeframe are required")

    cutoff = _utc(as_of, "as_of")
    observed = _utc(snapshot.observed_at, "snapshot.observed_at")
    if observed > cutoff:
        raise EvidenceExportError("snapshot observation is after as_of")

    if snapshot.risk_tiers and not snapshot.risk_tiers_pit_eligible:
        raise EvidenceExportError(
            "risk tiers are operational-only and PIT-ineligible: "
            "risk_tiers_pit_eligible is false"
        )

    if risk_tier_observation is not None:
        required_observation_fields = {
            "schema", "observation_kind", "provider", "symbol", "endpoint",
            "td_mode", "received_at", "raw_payload_hash", "raw_payload",
        }
        if (
            not isinstance(risk_tier_observation, dict)
            or set(risk_tier_observation) != required_observation_fields
            or risk_tier_observation.get("schema") != "apex.risk-tier-observation.v1"
            or risk_tier_observation.get("observation_kind") != "LOCAL_CONFIG_OBSERVATION"
            or risk_tier_observation.get("provider") != snapshot.provider
            or risk_tier_observation.get("symbol") != snapshot.symbol
            or risk_tier_observation.get("endpoint") != "/api/v5/public/position-tiers"
            or risk_tier_observation.get("td_mode") not in {"cross", "isolated"}
        ):
            raise EvidenceExportError("local risk-tier observation contract is invalid")
        received_at = _utc(
            datetime.fromisoformat(str(risk_tier_observation["received_at"])),
            "risk_tier_observation.received_at",
        )
        if received_at > cutoff:
            raise EvidenceExportError("local risk-tier observation is after snapshot as_of")
        raw_payload = risk_tier_observation.get("raw_payload")
        raw_hash = risk_tier_observation.get("raw_payload_hash")
        if (
            not isinstance(raw_payload, dict)
            or not isinstance(raw_hash, str)
            or len(raw_hash) != 64
        ):
            raise EvidenceExportError("local risk-tier raw payload/hash is missing")
        try:
            int(raw_hash, 16)
        except ValueError as exc:
            raise EvidenceExportError("local risk-tier raw payload hash is invalid") from exc
        calculated_raw_hash = hashlib.sha256(
            json.dumps(
                raw_payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        if calculated_raw_hash != raw_hash:
            raise EvidenceExportError("local risk-tier raw payload hash mismatch")
        rows = raw_payload.get("data")
        if raw_payload.get("code") != "0" or not isinstance(rows, list) or not rows:
            raise EvidenceExportError("local risk-tier source response is invalid or empty")

    if contract_spec_observation is not None:
        required_contract_fields = {
            "schema", "observation_kind", "provider", "symbol", "endpoint",
            "received_at", "raw_payload_hash", "raw_payload",
        }
        if (
            not isinstance(contract_spec_observation, dict)
            or set(contract_spec_observation) != required_contract_fields
            or contract_spec_observation.get("schema") != "apex.contract-spec-observation.v1"
            or contract_spec_observation.get("observation_kind") != "LOCAL_CONFIG_OBSERVATION"
            or contract_spec_observation.get("provider") != snapshot.provider
            or contract_spec_observation.get("symbol") != snapshot.symbol
            or contract_spec_observation.get("endpoint") != "/api/v5/public/instruments"
        ):
            raise EvidenceExportError("local contract-spec observation contract is invalid")
        contract_received = _utc(
            datetime.fromisoformat(str(contract_spec_observation["received_at"])),
            "contract_spec_observation.received_at",
        )
        if contract_received > cutoff:
            raise EvidenceExportError("local contract-spec observation is after snapshot as_of")
        contract_raw = contract_spec_observation.get("raw_payload")
        contract_hash = contract_spec_observation.get("raw_payload_hash")
        if (
            not isinstance(contract_raw, dict)
            or not isinstance(contract_hash, str)
            or len(contract_hash) != 64
        ):
            raise EvidenceExportError("local contract-spec raw payload/hash is missing")
        calculated_hash = hashlib.sha256(
            json.dumps(
                contract_raw, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        if calculated_hash != contract_hash:
            raise EvidenceExportError("local contract-spec raw payload hash mismatch")
        contract_rows = contract_raw.get("data")
        if (
            contract_raw.get("code") != "0"
            or not isinstance(contract_rows, list)
            or len(contract_rows) != 1
        ):
            raise EvidenceExportError("local contract-spec source response is invalid")
        contract = contract_rows[0]
        base_currency = snapshot.symbol.split("-", 1)[0]
        try:
            numeric = {
                key: Decimal(str(contract[key]))
                for key in ("ctVal", "ctMult", "lotSz", "minSz", "tickSz", "lever")
            }
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise EvidenceExportError("local contract-spec numeric fields are missing") from exc
        if (
            any(not value.is_finite() or value <= 0 for value in numeric.values())
            or contract.get("instId") != snapshot.symbol
            or contract.get("instType") != "SWAP"
            or contract.get("ctType") != "linear"
            or contract.get("ctValCcy") != base_currency
            or contract.get("settleCcy") != "USDT"
            or contract.get("state") != "live"
        ):
            raise EvidenceExportError("local contract-spec instrument scope or values invalid")

    payload = _payload(snapshot, risk_tier_observation, contract_spec_observation)
    field_keys = {"mark_price", "index_price", "funding_rate", "open_interest"}
    field_by_key: dict[str, Any] = {}
    for field_item in snapshot.field_provenance:
        if field_item.field_key in field_by_key:
            raise EvidenceExportError("duplicate per-field provenance key")
        field_by_key[field_item.field_key] = field_item
    if field_by_key.keys() != field_keys:
        missing_fields = field_keys - field_by_key.keys()
        extra_fields = field_by_key.keys() - field_keys
        raise EvidenceExportError(
            "missing or unexpected per-field snapshot provenance: "
            f"missing={sorted(missing_fields)}, extra={sorted(extra_fields)}"
        )
    for key, field_item in field_by_key.items():
        if field_item.provider.strip().lower() != snapshot.provider.strip().lower():
            raise EvidenceExportError(f"{key}: field provenance provider mismatch")
        if not field_item.pit_eligible:
            raise EvidenceExportError(f"{key}: snapshot field provenance is PIT-ineligible")
        if not field_item.raw_payload_hash or len(field_item.raw_payload_hash) != 64:
            raise EvidenceExportError(f"{key}: invalid raw payload hash")
        try:
            int(field_item.raw_payload_hash, 16)
        except ValueError as exc:
            raise EvidenceExportError(f"{key}: invalid raw payload hash") from exc
        field_observed = _utc(field_item.observed_at, f"{key}.observed_at")
        field_available = _utc(field_item.available_at, f"{key}.available_at")
        field_received = _utc(field_item.received_at, f"{key}.received_at")
        if field_available < field_observed:
            raise EvidenceExportError(f"{key}: available_at precedes observed_at")
        if field_received < field_available:
            raise EvidenceExportError(f"{key}: received_at precedes available_at")
        if max(field_observed, field_available, field_received) > cutoff:
            raise EvidenceExportError(f"{key}: point-in-time cutoff violation")

    required_keys = {
        "mark_price", "index_price", "funding_rate", "open_interest",
        *(item["key"] for item in payload["candles"]),
        *(item["key"] for item in payload["risk_tiers"]),
    }
    by_key: dict[str, EvidenceProvenance] = {}
    seen_ids: set[str] = set()
    for item in provenance:
        if not isinstance(item, EvidenceProvenance):
            raise EvidenceExportError("provenance entries must be EvidenceProvenance")
        if not item.evidence_id.strip() or item.evidence_id in seen_ids:
            raise EvidenceExportError("duplicate or missing source-native evidence_id")
        seen_ids.add(item.evidence_id)
        if not item.key.strip() or item.key in by_key or not item.source.strip():
            raise EvidenceExportError("duplicate key or missing evidence source/key")
        if item.origin not in {"LIVE_RESPONSE", "BACKFILL", "UNKNOWN"}:
            raise EvidenceExportError(f"{item.key}: evidence origin is invalid")
        if item.source_event_id_kind not in {"NATIVE_EVENT_ID", "DERIVED_ROW_KEY"}:
            raise EvidenceExportError(f"{item.key}: source event ID kind is invalid")
        if item.source_timestamp_kind not in {"source_row_timestamp", "provider_event_time"}:
            raise EvidenceExportError(f"{item.key}: source timestamp kind is not PIT-certified")
        if not isinstance(item.source_event_id, str) or not item.source_event_id.strip():
            raise EvidenceExportError(f"{item.key}: source event/row identity is missing")
        if item.timestamp_precision not in _ALLOWED_PRECISIONS:
            raise EvidenceExportError("unsupported or missing source timestamp precision")
        observed_at = _utc(item.observed_at, f"{item.key}.observed_at")
        available_at = _utc(item.available_at, f"{item.key}.available_at")
        received_at = _utc(item.received_at, f"{item.key}.received_at")
        if available_at < observed_at:
            raise EvidenceExportError(f"{item.key}: available_at precedes observed_at")
        if received_at < available_at:
            raise EvidenceExportError(f"{item.key}: received_at precedes available_at")
        if observed_at > cutoff or available_at > cutoff or received_at > cutoff:
            raise EvidenceExportError(f"{item.key}: point-in-time cutoff violation")
        by_key[item.key] = item

    for key, field_item in field_by_key.items():
        evidence_item = by_key.get(key)
        if evidence_item is None:
            continue
        if evidence_item.source.strip().lower() != field_item.provider.strip().lower():
            raise EvidenceExportError(f"{key}: evidence provider differs from snapshot provenance")
        if evidence_item.source_event_id != field_item.source_event_id:
            raise EvidenceExportError(f"{key}: source event ID differs from snapshot provenance")
        if evidence_item.source_timestamp_kind != field_item.source_timestamp_kind:
            raise EvidenceExportError(
                f"{key}: source timestamp kind differs from snapshot provenance"
            )
        if evidence_item.raw_payload_hash != field_item.raw_payload_hash:
            raise EvidenceExportError(f"{key}: raw payload hash differs from snapshot provenance")
        evidence_observed = _utc(
            evidence_item.observed_at, f"{key}.evidence.observed_at"
        )
        evidence_available = _utc(
            evidence_item.available_at, f"{key}.evidence.available_at"
        )
        evidence_received = _utc(
            evidence_item.received_at, f"{key}.evidence.received_at"
        )
        if (
            evidence_observed != field_item.observed_at
            or evidence_available != field_item.available_at
            or evidence_received != field_item.received_at
        ):
            raise EvidenceExportError(f"{key}: evidence clocks differ from snapshot provenance")

    missing = required_keys - by_key.keys()
    extra = by_key.keys() - required_keys
    if missing:
        raise EvidenceExportError(
            "missing source-native provenance for: " + ", ".join(sorted(missing))
        )
    if extra:
        raise EvidenceExportError("provenance references unknown payload keys")

    evidence = [
        {
            "evidence_id": item.evidence_id,
            "key": item.key,
            "source": item.source,
            "observed_at": _timestamp(item.observed_at),
            "available_at": _timestamp(item.available_at),
            "received_at": _timestamp(item.received_at),
            "timestamp_precision": item.timestamp_precision,
            "source_event_id": item.source_event_id,
            "source_event_id_kind": item.source_event_id_kind,
            "source_timestamp_kind": item.source_timestamp_kind,
            "raw_payload_hash": item.raw_payload_hash,
            "origin": item.origin,
        }
        for item in sorted(by_key.values(), key=lambda value: value.key)
    ]
    document = {
        "schema_version": SCHEMA_VERSION,
        "scope": {
            "provider": snapshot.provider,
            "symbol": snapshot.symbol,
            "contract_id": snapshot.contract_id,
            "domain": "CRYPTO_FUTURES",
            "timeframe": timeframe,
            "as_of": _timestamp(cutoff),
        },
        "payload": payload,
        "evidence": evidence,
    }
    canonical = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return EvidenceExport(
        schema_version=SCHEMA_VERSION,
        snapshot_id=digest,
        content_hash=digest,
        symbol=snapshot.symbol,
        domain="CRYPTO_FUTURES",
        timeframe=timeframe,
        provider=snapshot.provider,
        as_of=cutoff,
        engine_id=engine_id,
        engine_version=engine_version,
        canonical_json=canonical,
    )
