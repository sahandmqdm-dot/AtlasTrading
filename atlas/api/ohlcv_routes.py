"""Authenticated, read-only OHLCV contract endpoint for Atlas consumers."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from starlette.requests import Request
from starlette.responses import JSONResponse

from atlas.market_data.ohlcv_contract import (
    CONTRACT_ID,
    normalize_symbol,
    normalize_timeframe,
    parse_utc_bound,
    timeframe_milliseconds,
)


def _auth_denied(request: Request) -> JSONResponse | None:
    # OHLCV is a read-only consumer contract: never accept the general API token.
    candidates = [
        os.getenv("ATLAS_OHLCV_READ_TOKEN", ""),
        os.getenv("ATLAS_READONLY_TOKEN", ""),
        os.getenv("CHARTANALYZER_READONLY_TOKEN", ""),
    ]
    tokens = [value for value in candidates if isinstance(value, str) and len(value) >= 32]
    if not tokens:
        return JSONResponse(
            {
                "schema": CONTRACT_ID,
                "status": "UNAVAILABLE",
                "error_code": "OHLCV_AUTH_NOT_CONFIGURED",
                "risk_authorized": False,
                "execution_authorized": False,
            },
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    supplied = request.headers.get("authorization", "")
    scheme, _, value = supplied.partition(" ")
    if (
        scheme.lower() != "bearer"
        or not value
        or not any(hmac.compare_digest(value, token) for token in tokens)
    ):
        return JSONResponse(
            {"error": "unauthorized", "error_code": "OHLCV_UNAUTHORIZED"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        )
    return None


def _iso_ms(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(int(value) / 1000, UTC).isoformat()


def _clock_verification(payload: dict) -> dict:
    """Treat embedded clock claims as untrusted without Clock Authority evidence."""
    meta = payload.get("_timestamp_metadata") if isinstance(payload, dict) else None
    meta = meta if isinstance(meta, dict) else {}
    sync_status = meta.get("clock_sync_status")
    clock_source = meta.get("clock_source")
    evidence_id = meta.get("clock_authority_evidence_id") or meta.get("clock_evidence_id")
    policy_status = meta.get("clock_policy_status")
    # An event-supplied evidence ID and status strings are claims, not proof.
    # Until the ID is resolved against the append-only Clock Authority journal
    # and its policy record is independently verified, never mark a candle trusted.
    verified = False
    return {
        "claimed_sync_status": sync_status or "MISSING",
        "claimed_clock_source": clock_source or "MISSING",
        "evidence_id_present": bool(evidence_id),
        "policy_status": policy_status or "MISSING",
        "verified_for_local_timestamping": verified,
        "status": "VERIFIED" if verified else "UNVERIFIED",
        "reason": "Clock Authority evidence ID has not been resolved and verified against the authoritative append-only journal; embedded clock claims are untrusted.",
    }


def _table_exists(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


async def market_data_ohlcv(request: Request) -> JSONResponse:
    """Return canonical CANDLE events plus explicitly unverified legacy bars."""
    denied = _auth_denied(request)
    if denied is not None:
        return denied
    params = request.query_params
    try:
        symbol = normalize_symbol(params.get("symbol", ""))
        timeframe = normalize_timeframe(params.get("timeframe", ""))
        start = parse_utc_bound(params.get("from"), "from")
        end = parse_utc_bound(params.get("to"), "to")
        if start is not None and end is not None and start >= end:
            raise ValueError("from must be earlier than to")
        limit = int(params.get("limit", "500"))
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
    except (TypeError, ValueError) as exc:
        return JSONResponse(
            {
                "schema": CONTRACT_ID,
                "status": "INVALID_REQUEST",
                "error": str(exc),
                "risk_authorized": False,
                "execution_authorized": False,
            },
            status_code=422,
        )
    venue = params.get("venue", "").strip().lower() or None
    market_type = params.get("market_type", "").strip().upper() or None
    db_path = Path(request.app.state.data_dir) / "atlas_market_data.sqlite3"
    if not db_path.is_file():
        return JSONResponse(
            {
                "schema": CONTRACT_ID,
                "status": "UNAVAILABLE",
                "error_code": "OHLCV_PRIMARY_STORE_MISSING",
                "risk_authorized": False,
                "execution_authorized": False,
            },
            status_code=503,
        )
    events: list[dict] = []
    legacy: list[dict] = []
    invalid_rows = 0
    lineage_ineligible_rows = 0
    clock_unverified_rows = 0
    clock_verified_rows = 0
    legacy_pit_ineligible_rows = 0
    unknown_volume_unit_rows = 0
    try:
        uri = "file:" + db_path.resolve().as_posix() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        from atlas.api.app import _attach_market_data_partitions, _market_data_partition_paths

        partition_paths = _market_data_partition_paths(Path(request.app.state.data_dir), db_path)
        schemas = _attach_market_data_partitions(db, partition_paths)
        has_events = _table_exists(db, "market_events")
        has_candles = _table_exists(db, "candles")
        has_evidence = _table_exists(db, "candle_evidence")
        if not has_events and not has_candles:
            db.close()
            return JSONResponse(
                {
                    "schema": CONTRACT_ID,
                    "status": "UNAVAILABLE",
                    "error_code": "OHLCV_STORE_NOT_INITIALIZED",
                    "risk_authorized": False,
                    "execution_authorized": False,
                },
                status_code=503,
            )
        start_ms = int(start.timestamp() * 1000) if start else None
        end_ms = int(end.timestamp() * 1000) if end else None
        if has_events:
            clauses = [
                "kind='CANDLE'",
                "symbol=?",
                "json_valid(payload_json)=1",
                "json_extract(payload_json, '$.interval')=?",
            ]
            args: list[object] = [symbol, timeframe]
            if venue:
                clauses.append("lower(venue)=?")
                args.append(venue)
            if market_type:
                clauses.append("upper(market_type)=?")
                args.append(market_type)
            if start_ms is not None:
                clauses.append("CAST(json_extract(payload_json, '$.open_time_ms') AS INTEGER)>=?")
                args.append(start_ms)
            if end_ms is not None:
                clauses.append("CAST(json_extract(payload_json, '$.open_time_ms') AS INTEGER)<?")
                args.append(end_ms)
            select_sql = """SELECT event_id,venue,symbol,market_type,exchange_ts_ms,received_at,
                     available_at,observed_at,source,raw_payload_hash,payload_json,
                     json_extract(payload_json, '$.open_time_ms') AS open_time_ms,
                     json_extract(payload_json, '$.close_time_ms') AS close_time_ms,
                     json_extract(payload_json, '$.open') AS open_value,
                     json_extract(payload_json, '$.high') AS high_value,
                     json_extract(payload_json, '$.low') AS low_value,
                     json_extract(payload_json, '$.close') AS close_value,
                     json_extract(payload_json, '$.volume_base') AS volume_base,
                     json_extract(payload_json, '$.volume_contracts') AS volume_contracts,
                     json_extract(payload_json, '$.turnover_quote') AS quote_turnover,
                     json_extract(payload_json, '$.is_closed') AS is_closed
                     FROM {schema}.market_events WHERE """ + " AND ".join(clauses)
            branches = [select_sql.format(schema=schema) for schema in schemas]
            sql = (
                "SELECT * FROM ("
                + " UNION ALL ".join(branches)
                + ") "
                + "ORDER BY open_time_ms DESC LIMIT ?"
            )
            event_args = args * len(schemas) + [limit]
            for row in db.execute(sql, event_args):
                item = dict(row)
                payload = json.loads(item["payload_json"])
                clock_verification = _clock_verification(payload)
                clock_verified = clock_verification["verified_for_local_timestamping"]
                clock_unverified_rows += int(not clock_verified)
                clock_verified_rows += int(clock_verified)
                complete_lineage = (
                    all(
                        item.get(k)
                        for k in (
                            "event_id",
                            "observed_at",
                            "available_at",
                            "received_at",
                            "raw_payload_hash",
                        )
                    )
                    and clock_verified
                )
                lineage_ineligible_rows += int(not complete_lineage)
                volume_value = (
                    item["volume_base"]
                    if item["volume_base"] is not None
                    else item["volume_contracts"]
                )
                volume_unit = (
                    "BASE_ASSET"
                    if item["volume_base"] is not None
                    else "CONTRACTS"
                    if item["volume_contracts"] is not None
                    else "UNKNOWN"
                )
                unknown_volume_unit_rows += int(volume_unit == "UNKNOWN")
                if (
                    item["open_time_ms"] is None
                    or volume_value is None
                    or any(
                        item[k] is None
                        for k in ("open_value", "high_value", "low_value", "close_value")
                    )
                ):
                    invalid_rows += 1
                    continue
                opened = _iso_ms(item["open_time_ms"])
                closed = _iso_ms(item["close_time_ms"] or item["exchange_ts_ms"])
                canonical_payload = json.dumps(
                    payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
                events.append(
                    {
                        "record_id": item["event_id"],
                        "venue": item["venue"],
                        "market_type": item["market_type"],
                        "symbol": item["symbol"],
                        "timeframe": timeframe,
                        "open_time": opened,
                        "close_time": closed,
                        "open": str(item["open_value"]),
                        "high": str(item["high_value"]),
                        "low": str(item["low_value"]),
                        "close": str(item["close_value"]),
                        "volume": str(volume_value),
                        "volume_unit": volume_unit,
                        "quote_turnover": str(item["quote_turnover"])
                        if item["quote_turnover"] is not None
                        else None,
                        "source": item["source"],
                        "data_origin": "ATLAS_MARKET_EVENTS",
                        "clock_verification": clock_verification,
                        "normalized_payload_hash": hashlib.sha256(
                            canonical_payload.encode("utf-8")
                        ).hexdigest(),
                        "payload_hash_kind": "ATLAS_CANONICAL_JSON_SHA256",
                        "is_closed": None if item["is_closed"] is None else bool(item["is_closed"]),
                        "provenance": {
                            "source_event_id": item["event_id"],
                            "source_event_id_kind": "ATLAS_EVENT_ID",
                            "origin": item["source"],
                            "source_endpoint": None,
                            "observed_at": item["observed_at"],
                            "available_at": item["available_at"],
                            "received_at": item["received_at"],
                            "timestamp_precision": "ms",
                            "source_timestamp_kind": "EXCHANGE_CANDLE_OPEN_TIME",
                            "raw_payload_hash": item["raw_payload_hash"],
                            "evidence_status": "LINEAGE_PRESENT_NOT_CERTIFIED"
                            if complete_lineage
                            else "INELIGIBLE",
                        },
                        "pit_eligible": False,
                        "risk_authorized": False,
                        "execution_authorized": False,
                    }
                )
        if has_candles and (market_type is None or market_type == "UNKNOWN"):
            clauses = ["symbol=?", "timeframe=?"]
            args = [symbol, timeframe]
            if venue:
                clauses.append("lower(source)=?")
                args.append(venue)
            if start is not None:
                clauses.append("julianday(timestamp)>=julianday(?)")
                args.append(start.isoformat())
            if end is not None:
                clauses.append("julianday(timestamp)<julianday(?)")
                args.append(end.isoformat())
            args.append(limit)
            if has_evidence:
                evidence_sql = """LEFT JOIN candle_evidence e USING(symbol,timeframe,timestamp)"""
                evidence_cols = """e.source_event_id,e.source_event_id_kind,e.origin,e.source_endpoint,
                    e.observed_at,e.available_at,e.received_at,e.timestamp_precision,
                    e.source_timestamp_kind,e.raw_payload_hash,e.evidence_status"""
            else:
                evidence_sql = ""
                evidence_cols = """NULL AS source_event_id,NULL AS source_event_id_kind,
                    c.source AS origin,NULL AS source_endpoint,NULL AS observed_at,NULL AS available_at,
                    NULL AS received_at,NULL AS timestamp_precision,NULL AS source_timestamp_kind,
                    NULL AS raw_payload_hash,'INELIGIBLE' AS evidence_status"""
            sql = f"""SELECT c.timestamp,c.open,c.high,c.low,c.close,c.volume,c.volume_unit,c.source,
                c.quote_unit,c.source_price_unit,c.normalization,{evidence_cols}
                FROM candles c {evidence_sql} WHERE {" AND ".join(clauses)}
                ORDER BY c.timestamp DESC LIMIT ?"""
            for row in db.execute(sql, args):
                item = dict(row)
                legacy_pit_ineligible_rows += int(item["evidence_status"] != "CERTIFIED")
                clock_unverified_rows += 1
                try:
                    opened_dt = datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00"))
                    if opened_dt.tzinfo is None or opened_dt.utcoffset() is None:
                        raise ValueError("naive timestamp")
                except (TypeError, ValueError):
                    invalid_rows += 1
                    continue
                close_dt = opened_dt.astimezone(UTC) + timedelta(
                    milliseconds=timeframe_milliseconds(timeframe)
                )
                legacy.append(
                    {
                        "record_id": f"legacy:{item['source']}:{symbol}:{timeframe}:{item['timestamp']}",
                        "venue": None,
                        "market_type": "UNKNOWN",
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "open_time": opened_dt.astimezone(UTC).isoformat(),
                        "close_time": close_dt.isoformat(),
                        "open": str(item["open"]),
                        "high": str(item["high"]),
                        "low": str(item["low"]),
                        "close": str(item["close"]),
                        "volume": str(item["volume"]),
                        "volume_unit": item["volume_unit"],
                        "quote_turnover": None,
                        "source": item["source"],
                        "data_origin": "LEGACY_OHLCV_STORE",
                        "clock_verification": {
                            "claimed_sync_status": "MISSING",
                            "claimed_clock_source": "LEGACY",
                            "evidence_id_present": False,
                            "policy_status": "MISSING",
                            "verified_for_local_timestamping": False,
                            "status": "UNVERIFIED",
                            "reason": "Legacy candle rows have no event-level Clock Authority evidence.",
                        },
                        "is_closed": True,
                        "quote_unit": item["quote_unit"],
                        "source_price_unit": item["source_price_unit"],
                        "normalization": item["normalization"],
                        "provenance": {
                            "source_event_id": item["source_event_id"],
                            "source_event_id_kind": item["source_event_id_kind"],
                            "origin": item["origin"],
                            "source_endpoint": item["source_endpoint"],
                            "observed_at": item["observed_at"],
                            "available_at": item["available_at"],
                            "received_at": item["received_at"],
                            "timestamp_precision": item["timestamp_precision"],
                            "source_timestamp_kind": item["source_timestamp_kind"],
                            "raw_payload_hash": item["raw_payload_hash"],
                            "evidence_status": item["evidence_status"] or "INELIGIBLE",
                        },
                        # Legacy evidence certification does not establish event-level Clock Authority.
                        "pit_eligible": False,
                        "risk_authorized": False,
                        "execution_authorized": False,
                    }
                )
        db.close()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        return JSONResponse(
            {
                "schema": CONTRACT_ID,
                "status": "UNAVAILABLE",
                "error_code": "OHLCV_READ_FAILED",
                "detail": " ".join(str(exc).split())[:180],
                "risk_authorized": False,
                "execution_authorized": False,
            },
            status_code=503,
        )
    combined = sorted(
        events + legacy, key=lambda x: (x["open_time"], x.get("venue") or "", x["source"])
    )
    identity_groups: dict[tuple, list[dict]] = {}
    for item in combined:
        identity = (
            item.get("venue"),
            item.get("market_type"),
            item["symbol"],
            item["timeframe"],
            item["open_time"],
            item["source"],
        )
        identity_groups.setdefault(identity, []).append(item)
    conflicting_groups = 0
    for group in identity_groups.values():
        if len(group) > 1:
            signatures = {
                (x["open"], x["high"], x["low"], x["close"], x["volume"], x.get("volume_unit"))
                for x in group
            }
            conflict = len(signatures) > 1
            conflicting_groups += int(conflict)
            for item in group:
                item["duplicate_count"] = len(group)
                item["identity_conflict"] = conflict
    has_more = len(combined) > limit or len(events) >= limit or len(legacy) >= limit
    combined = combined[-limit:]
    status = (
        "DEGRADED"
        if (
            invalid_rows
            or conflicting_groups
            or lineage_ineligible_rows
            or legacy_pit_ineligible_rows
            or unknown_volume_unit_rows
            or clock_unverified_rows
        )
        else ("OK" if combined else "NO_DATA")
    )
    response = {
        "schema": CONTRACT_ID,
        "status": status,
        "query": {
            "symbol": symbol,
            "timeframe": timeframe,
            "venue": venue,
            "market_type": market_type,
            "from": start.isoformat() if start else None,
            "to": end.isoformat() if end else None,
            "limit": limit,
        },
        "count": len(combined),
        "candles": combined,
        "has_more": has_more,
        "invalid_rows_skipped": invalid_rows,
        "lineage_ineligible_rows": lineage_ineligible_rows,
        "legacy_pit_ineligible_rows": legacy_pit_ineligible_rows,
        "clock_unverified_rows": clock_unverified_rows,
        "clock_verified_rows": clock_verified_rows,
        "clock_authority_status": "VERIFIED_FOR_LOCAL_TIMESTAMPING"
        if clock_unverified_rows == 0
        else "UNVERIFIED",
        "unknown_volume_unit_rows": unknown_volume_unit_rows,
        "conflicting_identity_groups": conflicting_groups,
        "partition_count": len(schemas),
        "data_store_mode": "PARTITIONED_READ_ONLY" if len(schemas) > 1 else "SINGLE_FILE",
        "read_only": True,
        "pit_status": "NOT_CERTIFIED",
        "pit_certified": False,
        "risk_authorized": False,
        "execution_authorized": False,
        "order_submission_enabled": False,
    }
    return JSONResponse(response, headers={"Cache-Control": "no-store", "Vary": "Authorization"})
