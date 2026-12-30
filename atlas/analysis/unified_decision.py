"""Fail-closed cross-engine decision fusion over persisted evidence only.

This module never creates prices, brackets, timestamps, or execution permission.
Cross-engine consensus requires a shared snapshot, verified lineage, a common
instrument/timeframe/market type/horizon, and live validity windows.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
from typing import Any, Iterable, Mapping


_DIRECTIONS = {"LONG", "SHORT", "WAIT", "NO_TRADE"}


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _result(status: str, reason: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    first = rows[0] if rows else {}
    return {
        "status": status,
        "reason": reason,
        "symbol": first.get("symbol"),
        "timeframe": first.get("timeframe"),
        "market_type": first.get("market_type"),
        "horizon": first.get("horizon"),
        "snapshot_id": first.get("snapshot_id"),
        "side": None,
        "sources": sorted({str(row.get("source", "UNKNOWN")) for row in rows}),
        "evidence_count": len(rows),
        "entry": None,
        "stop_loss": None,
        "take_profit_1": None,
        "take_profit_2": None,
        "bracket_status": "NOT_AVAILABLE",
        "risk_authorized": False,
        "execution_authorized": False,
    }


def build_unified_decision(
    evidence: Iterable[Mapping[str, Any]],
    *,
    primary_source: str = "atlas",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fuse source-level decisions only when their evidence is comparable.

    Each evidence mapping must carry source, symbol, timeframe, market_type,
    direction, snapshot_id, available_at, expires_at and lineage_verified.
    Price levels are copied only from a valid primary-source bracket; they are
    never averaged, inferred, or synthesized.
    """
    rows = [dict(item) for item in evidence]
    if not rows:
        return _result("INSUFFICIENT_DATA", "NO_PERSISTED_EVIDENCE", rows)

    identity = {
        (
            str(row.get("symbol", "")).strip().upper(),
            str(row.get("timeframe", "")).strip().lower(),
            str(row.get("market_type", "")).strip().lower(),
            str(row.get("horizon") or "").strip().lower(),
        )
        for row in rows
    }
    if len(identity) != 1:
        return _result("NOT_COMPARABLE", "INSTRUMENT_TIMEFRAME_MARKET_TYPE_OR_HORIZON_MISMATCH", rows)
    scope = next(iter(identity))
    unknown_scope_values = {"unknown", "not_recorded", "none", "null", "n/a"}
    if any(not part or part in unknown_scope_values for part in scope):
        return _result("NOT_COMPARABLE", "INSTRUMENT_TIMEFRAME_MARKET_TYPE_OR_HORIZON_MISMATCH", rows)

    snapshots = {str(row.get("snapshot_id") or "").strip() for row in rows}
    if "" in snapshots:
        return _result("UNLINKED", "SHARED_SNAPSHOT_ID_MISSING", rows)
    if len(snapshots) != 1:
        return _result("SNAPSHOT_MISMATCH", "SOURCES_USED_DIFFERENT_SNAPSHOTS", rows)

    if any(row.get("lineage_verified") is not True for row in rows):
        return _result("INSUFFICIENT_DATA", "SOURCE_LINEAGE_NOT_VERIFIED", rows)

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    for row in rows:
        available = _parse_utc(row.get("available_at"))
        expires = _parse_utc(row.get("expires_at"))
        if available is None or expires is None:
            return _result("INSUFFICIENT_DATA", "AVAILABILITY_OR_EXPIRY_NOT_PROVEN", rows)
        if available > now_utc:
            return _result("INSUFFICIENT_DATA", "AVAILABILITY_TIME_IS_IN_THE_FUTURE", rows)
        if expires <= now_utc or str(row.get("freshness", "FRESH")).upper() != "FRESH":
            return _result("STALE", "AT_LEAST_ONE_SOURCE_IS_EXPIRED_OR_STALE", rows)

    sources = {str(row.get("source", "")).strip().lower() for row in rows}
    if "" in sources or len(sources) < 2:
        return _result("SOURCE_ONLY", "AT_LEAST_TWO_DISTINCT_ENGINES_REQUIRED", rows)

    directions = {str(row.get("direction", "")).strip().upper() for row in rows}
    if not directions.issubset(_DIRECTIONS):
        return _result("INSUFFICIENT_DATA", "UNKNOWN_OR_UNSUPPORTED_DIRECTION", rows)
    if len(directions) != 1:
        return _result("CONFLICT", "CROSS_ENGINE_DIRECTIONS_DISAGREE", rows)

    side = next(iter(directions))
    if side == "NO_TRADE":
        return _result("NO_TRADE", "ALL_ENGINES_BLOCKED_OR_DECLINED", rows)
    if side == "WAIT":
        return _result("WAIT", "ALL_ENGINES_ABSTAINED", rows)

    result = _result(f"UNIFIED_{side}", "SHARED_SNAPSHOT_AND_DIRECTION_CONFIRMED", rows)
    result["side"] = side
    primary = next(
        (row for row in rows if str(row.get("source", "")).strip().lower() == primary_source.lower()),
        None,
    )
    if primary is None:
        result["bracket_status"] = "PRIMARY_BRACKET_SOURCE_MISSING"
        return result

    fields = ("entry", "stop_loss", "take_profit_1", "take_profit_2")
    values: dict[str, float] = {}
    for field in fields:
        value = primary.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)) or float(value) <= 0:
            result["bracket_status"] = "PRIMARY_BRACKET_INCOMPLETE_OR_INVALID"
            return result
        values[field] = float(value)

    entry, stop = values["entry"], values["stop_loss"]
    tp1, tp2 = values["take_profit_1"], values["take_profit_2"]
    bracket_valid = (stop < entry < tp1 <= tp2) if side == "LONG" else (tp2 <= tp1 < entry < stop)
    if not bracket_valid:
        result["bracket_status"] = "PRIMARY_BRACKET_PRICE_ORDER_INVALID"
        return result

    result.update(values)
    result["bracket_status"] = "PRIMARY_BRACKET_PERSISTED_AND_VALID"
    return result
