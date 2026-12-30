"""Atlas read-only consumer for APEX-authoritative immutable snapshots.

No provider calls, snapshot refresh, order methods or execution paths exist here.
The adapter verifies the APEX envelope and exposes typed Atlas market inputs.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from atlas.market_data.base import OHLCV
from atlas.market_data.snapshot import FieldProvenance

SHARED_SCHEMA = "apex.shared-market.v1"
KEY_PATTERN = re.compile(r"^(?P<base>[A-Za-z_][A-Za-z0-9_]*)(?:\[\d+\])?$")
_ALLOWED_PRECISIONS = {"s", "ms", "us", "ns"}
ACTIVE_FUTURES_SYMBOLS = frozenset(
    {"BTCUSDT", "ETHUSDT", "ZECUSDT", "SOLUSDT", "XRPUSDT", "NEARUSDT"}
)


class APEXSnapshotError(ValueError):
    """APEX snapshot is invalid or cannot be safely consumed by Atlas."""


@dataclass(frozen=True, slots=True)
class AtlasSharedSnapshot:
    snapshot_id: str
    snapshot_content_hash: str
    symbol: str
    provider: str
    contract_id: str
    domain: str
    timeframe: str
    as_of: datetime
    created_at: datetime
    mark_price: Decimal
    index_price: Decimal
    funding_rate: Decimal
    open_interest: Decimal
    candles: tuple[OHLCV, ...]
    field_provenance: tuple[FieldProvenance, ...]
    risk_tiers: tuple[dict[str, Any], ...]
    contract_spec: dict[str, Any] | None
    order_book: dict[str, Any] | None
    source_evidence: tuple[dict[str, Any], ...]


def _time(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise APEXSnapshotError(f"{label} is missing")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise APEXSnapshotError(f"{label} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise APEXSnapshotError(f"{label} must be timezone-aware")
    return parsed


def _decimal(value: Any, label: str, *, positive: bool = False) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise APEXSnapshotError(f"{label} is not a valid Decimal") from exc
    if not parsed.is_finite() or (positive and parsed <= 0):
        raise APEXSnapshotError(f"{label} is non-finite or outside its allowed range")
    return parsed


def _canonical(value: Any) -> str:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise APEXSnapshotError("snapshot JSON is not canonicalizable") from exc


def consume_apex_snapshot(envelope: Mapping[str, Any]) -> AtlasSharedSnapshot:
    """Verify the exact APEX envelope and return typed, read-only Atlas inputs."""
    if not isinstance(envelope, Mapping):
        raise APEXSnapshotError("snapshot envelope must be an object")
    snapshot_id = envelope.get("snapshot_id")
    symbol = envelope.get("symbol")
    domain = envelope.get("domain")
    timeframe = envelope.get("timeframe")
    schema_version = envelope.get("schema_version")
    payload_json = envelope.get("payload_json")
    raw_inputs = envelope.get("inputs")
    if not all(isinstance(item, str) and item.strip() for item in (
        snapshot_id, symbol, domain, timeframe, schema_version
    )):
        raise APEXSnapshotError("snapshot identity or scope is incomplete")
    if schema_version != SHARED_SCHEMA or domain != "CRYPTO_FUTURES":
        raise APEXSnapshotError("unsupported shared snapshot schema or domain")
    normalized_symbol = symbol.strip().upper()
    if normalized_symbol.endswith("-USDT-SWAP"):
        normalized_symbol = normalized_symbol[:-10] + "USDT"
    if normalized_symbol not in ACTIVE_FUTURES_SYMBOLS:
        raise APEXSnapshotError("symbol is outside the active Atlas futures universe")
    if not isinstance(payload_json, str) or len(payload_json) > 12_000_000:
        raise APEXSnapshotError("payload_json is missing or exceeds size limit")
    if not isinstance(raw_inputs, list) or len(raw_inputs) > 20_100:
        raise APEXSnapshotError("snapshot inputs are missing or exceed size limit")
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise APEXSnapshotError("payload_json is invalid") from exc
    if not isinstance(payload, dict) or _canonical(payload) != payload_json:
        raise APEXSnapshotError("payload_json is not canonical")
    as_of = _time(envelope.get("as_of"), "as_of")
    created_at = _time(envelope.get("created_at"), "created_at")
    if created_at < as_of:
        raise APEXSnapshotError("created_at precedes as_of")

    normalized_inputs: dict[str, dict[str, Any]] = {}
    identity_inputs: list[dict[str, str]] = []
    for index, item in enumerate(raw_inputs):
        if not isinstance(item, dict):
            raise APEXSnapshotError(f"inputs[{index}] is invalid")
        input_id, key, source = item.get("input_id"), item.get("key"), item.get("source")
        if not all(isinstance(value, str) and value.strip() for value in (input_id, key, source)):
            raise APEXSnapshotError(f"inputs[{index}] identity is incomplete")
        if input_id in normalized_inputs or key not in payload:
            raise APEXSnapshotError("duplicate input ID or missing payload key")
        observed_at = _time(item.get("observed_at"), f"{key}.observed_at")
        available_at = _time(item.get("available_at"), f"{key}.available_at")
        if available_at < observed_at or max(observed_at, available_at) > as_of:
            raise APEXSnapshotError(f"{key}: invalid PIT input clocks")
        normalized_inputs[input_id] = {
            "key": key, "source": source,
            "observed_at": observed_at, "available_at": available_at,
        }
        identity_inputs.append({
            "input_id": input_id, "key": key, "source": source,
            "observed_at": observed_at.isoformat(),
            "available_at": available_at.isoformat(),
        })

    identity = {
        "schema_version": schema_version, "symbol": symbol, "domain": domain,
        "timeframe": timeframe, "as_of": as_of.isoformat(),
        "created_at": created_at.isoformat(), "payload": payload,
        "inputs": identity_inputs,
    }
    calculated_id = hashlib.sha256(_canonical(identity).encode("utf-8")).hexdigest()
    if calculated_id != snapshot_id:
        raise APEXSnapshotError("APEX snapshot identity hash mismatch")

    required = {"mark_price", "index_price", "funding_rate", "open_interest", "candles"}
    if not required.issubset(payload):
        raise APEXSnapshotError("shared futures payload is incomplete")
    mark_price = _decimal(payload["mark_price"], "mark_price", positive=True)
    index_price = _decimal(payload["index_price"], "index_price", positive=True)
    funding_rate = _decimal(payload["funding_rate"], "funding_rate")
    open_interest = _decimal(payload["open_interest"], "open_interest")
    if open_interest < 0:
        raise APEXSnapshotError("open_interest cannot be negative")
    raw_candles = payload["candles"]
    if not isinstance(raw_candles, list) or not raw_candles or len(raw_candles) > 10_000:
        raise APEXSnapshotError("snapshot candle list is empty or exceeds size limit")

    manifest = payload.get("_source_manifest")
    if not isinstance(manifest, dict) or manifest.get("source_schema") != "atlas.evidence.v2":
        raise APEXSnapshotError("Atlas source manifest is missing or unsupported")
    scope = manifest.get("scope")
    evidence = manifest.get("evidence")
    provider = scope.get("provider") if isinstance(scope, dict) else None
    if not isinstance(provider, str) or not provider.strip():
        raise APEXSnapshotError("Atlas source provider is missing")
    if "binance" in provider.lower():
        raise APEXSnapshotError("Binance provider is prohibited by project policy")
    if (
        scope.get("symbol") != symbol or scope.get("domain") != domain
        or scope.get("timeframe") != timeframe
        or _time(scope.get("as_of"), "Atlas source as_of") != as_of
    ):
        raise APEXSnapshotError("Atlas source scope differs from APEX snapshot")
    source_hash = manifest.get("source_content_hash")
    if not isinstance(source_hash, str) or len(source_hash) != 64:
        raise APEXSnapshotError("Atlas source content hash is missing")
    try:
        int(source_hash, 16)
    except ValueError as exc:
        raise APEXSnapshotError("Atlas source content hash is invalid") from exc
    if not isinstance(evidence, list) or len(evidence) > 20_100:
        raise APEXSnapshotError("Atlas source evidence is missing or exceeds size limit")
    original_payload = {key: value for key, value in payload.items() if key != "_source_manifest"}
    source_document = {
        "schema_version": "atlas.evidence.v2", "scope": scope,
        "payload": original_payload, "evidence": evidence,
    }
    calculated_source_hash = hashlib.sha256(_canonical(source_document).encode("utf-8")).hexdigest()
    if calculated_source_hash != source_hash:
        raise APEXSnapshotError("Atlas source manifest hash mismatch")

    evidence_by_key: dict[str, dict[str, Any]] = {}
    evidence_ids: set[str] = set()
    for item in evidence:
        if not isinstance(item, dict):
            raise APEXSnapshotError("Atlas evidence item is invalid")
        evidence_id, key, source = item.get("evidence_id"), item.get("key"), item.get("source")
        if (
            not isinstance(evidence_id, str) or not evidence_id
            or evidence_id in evidence_ids or not isinstance(key, str)
            or key in evidence_by_key or source != provider
        ):
            raise APEXSnapshotError("Atlas evidence identity/provider is invalid")
        evidence_ids.add(evidence_id)
        match = KEY_PATTERN.fullmatch(key)
        if match is None:
            raise APEXSnapshotError(f"{key}: invalid source evidence key")
        base_key = match.group("base")
        input_item = normalized_inputs.get(evidence_id)
        if input_item is None or input_item["key"] != base_key or input_item["source"] != source:
            raise APEXSnapshotError(f"{key}: evidence does not match APEX input")
        precision = item.get("timestamp_precision")
        origin = item.get("origin")
        if origin not in {"LIVE_RESPONSE", "BACKFILL", "UNKNOWN"}:
            raise APEXSnapshotError(f"{key}: source evidence origin is missing or invalid")
        source_event_id = item.get("source_event_id")
        raw_hash = item.get("raw_payload_hash")
        if (
            precision not in _ALLOWED_PRECISIONS
            or not isinstance(source_event_id, str)
            or not source_event_id
        ):
            raise APEXSnapshotError(f"{key}: source identity or timestamp precision is missing")
        if not isinstance(raw_hash, str) or len(raw_hash) != 64:
            raise APEXSnapshotError(f"{key}: raw payload hash is missing")
        try:
            int(raw_hash, 16)
        except ValueError as exc:
            raise APEXSnapshotError(f"{key}: raw payload hash is invalid") from exc
        observed = _time(item.get("observed_at"), f"{key}.observed_at")
        available = _time(item.get("available_at"), f"{key}.available_at")
        received = _time(item.get("received_at"), f"{key}.received_at")
        if (
            available < observed
            or received < available
            or max(observed, available, received) > as_of
        ):
            raise APEXSnapshotError(f"{key}: source evidence clocks violate PIT rules")
        if observed != input_item["observed_at"] or available != input_item["available_at"]:
            raise APEXSnapshotError(f"{key}: source clocks differ from APEX input")
        evidence_by_key[key] = item

    expected_keys = {"mark_price", "index_price", "funding_rate", "open_interest"}
    expected_keys.update(f"candles[{index}]" for index in range(len(raw_candles)))
    risk_tiers = payload.get("risk_tiers", [])
    if not isinstance(risk_tiers, list):
        raise APEXSnapshotError("risk_tiers must be a list")
    expected_keys.update(f"risk_tiers[{index}]" for index in range(len(risk_tiers)))
    for context_key in ("contract_spec", "order_book"):
        if context_key in payload:
            expected_keys.add(context_key)
    if set(evidence_by_key) != expected_keys or evidence_ids != set(normalized_inputs):
        raise APEXSnapshotError("Atlas evidence coverage does not match APEX snapshot inputs")

    for context_key in ("contract_spec", "order_book"):
        if context_key not in payload:
            continue
        context = payload[context_key]
        if not isinstance(context, dict):
            raise APEXSnapshotError(f"{context_key} must be an object")
        context_item = evidence_by_key[context_key]
        if _time(context_item["observed_at"], f"{context_key}.observed_at") > as_of:
            raise APEXSnapshotError(f"{context_key} is after as_of")
    if "contract_spec" in payload:
        spec = payload["contract_spec"]
        if (
            spec.get("quote_coin") != "USDT" or spec.get("symbol_type") != "perpetual"
            or spec.get("symbol_status") != "normal" or not isinstance(spec.get("symbol"), str)
        ):
            raise APEXSnapshotError("contract_spec identity/status invalid")
        for field in ("size_multiplier", "minimum_trade_quantity", "price_step", "max_leverage"):
            _decimal(spec.get(field), f"contract_spec.{field}", positive=True)
        for field in ("maker_fee_rate_reference", "taker_fee_rate_reference"):
            if _decimal(spec.get(field), f"contract_spec.{field}") < 0:
                raise APEXSnapshotError(f"contract_spec.{field} cannot be negative")
        if spec.get("fee_rate_scope") != "EXCHANGE_CONTRACT_REFERENCE_NOT_ACCOUNT_EFFECTIVE":
            raise APEXSnapshotError("contract_spec fee scope is ambiguous")
        _time(spec.get("as_of"), "contract_spec.as_of")
    if "order_book" in payload:
        book = payload["order_book"]
        bid = _decimal(book.get("best_bid"), "order_book.best_bid", positive=True)
        ask = _decimal(book.get("best_ask"), "order_book.best_ask", positive=True)
        _decimal(book.get("best_bid_size"), "order_book.best_bid_size", positive=True)
        _decimal(book.get("best_ask_size"), "order_book.best_ask_size", positive=True)
        spread = _decimal(book.get("spread"), "order_book.spread", positive=True)
        spread_bps = _decimal(book.get("spread_bps"), "order_book.spread_bps", positive=True)
        expected_spread_bps = spread / ((ask + bid) / Decimal(2)) * Decimal(10000)
        if (
            ask <= bid or spread != ask - bid
            or abs(spread_bps - expected_spread_bps) > Decimal("0.000001")
        ):
            raise APEXSnapshotError("order_book spread/cross validation failed")
        _time(book.get("matching_engine_timestamp"), "order_book.matching_engine_timestamp")
    field_provenance: list[FieldProvenance] = []
    for key in ("mark_price", "index_price", "funding_rate", "open_interest"):
        item = evidence_by_key[key]
        field_provenance.append(FieldProvenance(
            field_key=key, provider=provider,
            source_event_id=item["source_event_id"],
            observed_at=_time(item["observed_at"], f"{key}.observed_at"),
            available_at=_time(item["available_at"], f"{key}.available_at"),
            received_at=_time(item["received_at"], f"{key}.received_at"),
            timestamp_precision=item["timestamp_precision"],
            raw_payload_hash=item["raw_payload_hash"],
            source_timestamp_kind=(
                item.get("source_timestamp_kind")
                if isinstance(item.get("source_timestamp_kind"), str)
                else None
            ),
        ))

    for context_key in ("contract_spec", "order_book"):
        if context_key in payload:
            item = evidence_by_key[context_key]
            field_provenance.append(FieldProvenance(
                field_key=context_key, provider=provider,
                source_event_id=item["source_event_id"],
                observed_at=_time(item["observed_at"], f"{context_key}.observed_at"),
                available_at=_time(item["available_at"], f"{context_key}.available_at"),
                received_at=_time(item["received_at"], f"{context_key}.received_at"),
                timestamp_precision=item["timestamp_precision"],
                raw_payload_hash=item["raw_payload_hash"],
                source_timestamp_kind=(
                    item.get("source_timestamp_kind")
                    if isinstance(item.get("source_timestamp_kind"), str)
                    else None
                ),
            ))
    candles: list[OHLCV] = []
    for index, item in enumerate(raw_candles):
        if not isinstance(item, dict):
            raise APEXSnapshotError(f"candles[{index}] is invalid")
        if (
            str(item.get("symbol", "")).upper() != symbol.upper()
            or item.get("timeframe") != timeframe
            or item.get("source") != provider
        ):
            raise APEXSnapshotError(f"candles[{index}] scope/provider mismatch")
        candle_time = _time(item.get("timestamp"), f"candles[{index}].timestamp")
        if candle_time > as_of:
            raise APEXSnapshotError(f"candles[{index}] is after as_of")
        row_evidence = evidence_by_key[f"candles[{index}]"]
        opening = _decimal(item.get("open"), f"candles[{index}].open", positive=True)
        high = _decimal(item.get("high"), f"candles[{index}].high", positive=True)
        low = _decimal(item.get("low"), f"candles[{index}].low", positive=True)
        close = _decimal(item.get("close"), f"candles[{index}].close", positive=True)
        volume = _decimal(item.get("volume"), f"candles[{index}].volume")
        if volume < 0 or high < max(opening, close, low) or low > min(opening, close, high):
            raise APEXSnapshotError(f"candles[{index}] OHLCV bounds are invalid")
        candles.append(OHLCV(
            timestamp=candle_time,
            open=opening, high=high, low=low, close=close, volume=volume,
            symbol=symbol, timeframe=timeframe, source=provider,
            source_event_id=row_evidence["source_event_id"],
            received_at=_time(row_evidence["received_at"], f"candles[{index}].received_at"),
            observed_at=_time(row_evidence["observed_at"], f"candles[{index}].observed_at"),
            available_at=_time(row_evidence["available_at"], f"candles[{index}].available_at"),
            timestamp_precision=row_evidence["timestamp_precision"],
            raw_payload_hash=row_evidence["raw_payload_hash"],
            source_timestamp_kind=(
                row_evidence.get("source_timestamp_kind")
                if isinstance(row_evidence.get("source_timestamp_kind"), str)
                else None
            ),
            source_event_id_kind=(
                row_evidence.get("source_event_id_kind")
                if isinstance(row_evidence.get("source_event_id_kind"), str)
                else None
            ),
        ))

    payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    return AtlasSharedSnapshot(
        snapshot_id=snapshot_id,
        snapshot_content_hash=payload_hash,
        symbol=symbol,
        provider=provider,
        contract_id=str(scope.get("contract_id") or symbol),
        domain=domain,
        timeframe=timeframe,
        as_of=as_of,
        created_at=created_at,
        mark_price=mark_price,
        index_price=index_price,
        funding_rate=funding_rate,
        open_interest=open_interest,
        candles=tuple(candles),
        field_provenance=tuple(field_provenance),
        risk_tiers=tuple(risk_tiers),
        contract_spec=payload.get("contract_spec"),
        order_book=payload.get("order_book"),
        source_evidence=tuple(evidence),
    )



def analyze_apex_snapshot(envelope: Mapping[str, Any]):
    """Run Atlas's existing 15-specialist analysis on the verified APEX snapshot.

    The function consumes only the supplied envelope. It does not refresh data,
    call an exchange, or create an order. Insufficient candle history fails closed.
    """
    snapshot = consume_apex_snapshot(envelope)
    if len(snapshot.candles) < 30:
        raise APEXSnapshotError(
            "Atlas specialist analysis requires at least 30 candles in the shared snapshot"
        )
    provider = snapshot.provider.strip().lower()
    contract_id = snapshot.contract_id.strip().upper()
    supported_contract = (
        (provider == "bybit" and contract_id.endswith("USDT"))
        or (provider == "okx" and contract_id.endswith("-USDT-SWAP"))
        or (provider == "bitget" and contract_id.endswith("-USDT-SWAP"))
    )
    if not supported_contract:
        raise APEXSnapshotError(
            "Atlas shared-snapshot analysis supports only verified Bybit/OKX USDT linear contracts"
        )

    match = re.fullmatch(r"([1-9][0-9]*)(m|h|d|w)", snapshot.timeframe.lower())
    if match is None:
        raise APEXSnapshotError("unsupported timeframe in shared snapshot")
    interval_seconds = int(match.group(1)) * {
        "m": 60, "h": 3600, "d": 86400, "w": 604800
    }[match.group(2)]

    from atlas.analysis.engine import analyze_candles

    return analyze_candles(
        list(snapshot.candles),
        max_age_seconds=max(120, interval_seconds * 2),
        now=snapshot.as_of,
        market_metrics={
            "funding_rate": float(snapshot.funding_rate),
            "open_interest": float(snapshot.open_interest),
            **({
                "order_flow_imbalance": float(Decimal(snapshot.order_book["order_book_imbalance"])),
                "spread_pct": float(Decimal(snapshot.order_book["spread_bps"]) / Decimal(100)),
            } if snapshot.order_book is not None else {}),
        },
        verified_futures_provider=(
            "okx:swap"
            if snapshot.provider.lower() == "okx"
            else "bitget:usdt_futures"
            if snapshot.provider.lower() == "bitget"
            else "bybit:linear"
        ),
    )



def build_engine_submission(snapshot: AtlasSharedSnapshot, scan: Any) -> dict[str, Any]:
    """Map Atlas's adjudicated result to a provenance-bound APEX submission."""
    engine_id = "atlas"
    engine_version = "atlas-specialist-pipeline/1.0"
    evidence_schema = "atlas-engine-evidence/1"
    final = scan.final_decision
    if final is None:
        raise APEXSnapshotError("Atlas final adjudication is missing")

    side = str(final.side).upper()
    status = str(final.status).upper()
    if not scan.data_quality.allowed:
        action = "INSUFFICIENT_DATA"
    elif status == "VETO":
        action = "NO_TRADE"
    elif status == "DECIDED" and side in {"LONG", "SHORT"}:
        action = side
    else:
        action = "WAIT"

    confidence = float(final.confidence) if action in {"LONG", "SHORT"} else 0.0
    if not 0.0 <= confidence <= 1.0:
        raise APEXSnapshotError("Atlas adjudicator confidence is outside [0, 1]")

    evidence: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []
    for row in snapshot.source_evidence:
        key = row["key"]
        if key != "funding_rate" and not key.startswith("candles["):
            # Current OI level, Mark and Index are not inputs to analyze_candles.
            continue
        if key == "funding_rate":
            value = str(snapshot.funding_rate)
            family = "DERIVATIVES"
            summary = f"Atlas FundingRateAgent input: funding_rate={value}"
        else:
            match = KEY_PATTERN.fullmatch(key)
            if match is None:
                raise APEXSnapshotError(f"{key}: invalid source evidence key")
            candle_index = int(key[key.index("[") + 1 : -1])
            value = format(snapshot.candles[candle_index].close, "f")
            family = "PRICE_ACTION"
            summary = f"Atlas 15-specialist OHLCV input {key}: close={value}"

        evidence.append({
            "evidence_id": row["evidence_id"],
            "family": family,
            "source": row["source"],
            "observed_at": row["observed_at"],
            "available_at": row["available_at"],
            "source_row_key": row["source_event_id"],
            "provenance_verified": True,
            "origin": row["origin"],
            "summary": summary,
            "value": value,
        })
        provenance.append({
            "evidence_id": row["evidence_id"],
            "provider": row["source"],
            "source_row_key": row["source_event_id"],
            "observed_at": row["observed_at"],
            "available_at": row["available_at"],
            "received_at": row["received_at"],
            "engine_id": engine_id,
            "engine_version": engine_version,
            "schema_version": evidence_schema,
        })

    if not evidence:
        raise APEXSnapshotError("Atlas submission has no source-bound evidence")
    generated_at = datetime.now(UTC)
    run_id = (
        scan.audit.run_id
        if scan.audit is not None and isinstance(scan.audit.run_id, str)
        else hashlib.sha256(
            f"{engine_id}:{snapshot.snapshot_id}:{engine_version}:run".encode()
        ).hexdigest()
    )
    proposal_id = hashlib.sha256(
        f"{engine_id}:{snapshot.snapshot_id}:{run_id}:{engine_version}".encode()
    ).hexdigest()
    rationale = " ".join(str(item) for item in final.reasoning) or (
        "Atlas deterministic adjudicator returned no directional conclusion."
    )
    limitations = [
        "OpenInterestAgent abstained because historical open-interest change is unavailable",
        (
            "Mark Price and Index Price are preserved in the snapshot but are not "
            "inputs to this candle-analysis pipeline"
        ),
        "This proposal is research output and does not authorize order execution",
    ]
    limitations.extend(str(reason) for reason in scan.data_quality.reasons)
    return {
        "schema_version": "apex.engine-submission.v1",
        "snapshot_id": snapshot.snapshot_id,
        "execution_mode": "READ_ONLY_RESEARCH",
        "execution_authorized": False,
        "order_routes_available": False,
        "proposal": {
            "proposal_id": proposal_id,
            "engine_id": engine_id,
            "engine_version": engine_version,
            "run_id": run_id,
            "input_snapshot_id": snapshot.snapshot_id,
            "symbol": snapshot.symbol,
            "domain": snapshot.domain,
            "timeframe": snapshot.timeframe,
            "action": action,
            "confidence": confidence,
            "as_of": snapshot.as_of.isoformat(),
            "generated_at": generated_at.isoformat(),
            "evidence": evidence,
            "rationale": rationale,
            "limitations": limitations,
        },
        "snapshot_content_hash": snapshot.snapshot_content_hash,
        "adapter_schema_version": "1.1",
        "evidence_provenance": provenance,
    }
