"""Persistent adjudicator research snapshots with a tamper-evident hash chain."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Any

from atlas.analysis.final_adjudicator import AdjudicatorDecision

DEFAULT_DATABASE = Path(__file__).resolve().parents[2] / "runtime" / "decision_history.sqlite3"

_BASE_FIELDS = (
    "id",
    "symbol",
    "timeframe",
    "timestamp",
    "price",
    "context_json",
    "specialists_json",
    "decision_json",
    "recorded_at",
)


def _canonical_hash(record: dict[str, Any], previous_hash: str) -> str:
    payload = {"previous_hash": previous_hash, "record": record}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _record_from_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {field: row[field] for field in _BASE_FIELDS}


def _ensure_schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS adjudicator_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, timeframe TEXT NOT NULL, timestamp TEXT NOT NULL,
            price REAL NOT NULL, context_json TEXT NOT NULL, specialists_json TEXT NOT NULL,
            decision_json TEXT NOT NULL, recorded_at TEXT NOT NULL,
            previous_hash TEXT, record_hash TEXT
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(adjudicator_history)")}
    if "previous_hash" not in columns:
        db.execute("ALTER TABLE adjudicator_history ADD COLUMN previous_hash TEXT")
    if "record_hash" not in columns:
        db.execute("ALTER TABLE adjudicator_history ADD COLUMN record_hash TEXT")

    # Hash-chain legacy rows in order before immutable triggers are installed.
    previous = ""
    rows = db.execute("SELECT * FROM adjudicator_history ORDER BY id ASC").fetchall()
    for row in rows:
        if row["record_hash"] and row["previous_hash"] is not None:
            previous = row["record_hash"]
            continue
        record = _record_from_row(row)
        digest = _canonical_hash(record, previous)
        db.execute(
            "UPDATE adjudicator_history SET previous_hash=?, record_hash=? WHERE id=?",
            (previous, digest, row["id"]),
        )
        previous = digest

    db.execute("""
        CREATE TRIGGER IF NOT EXISTS adjudicator_history_no_update
        BEFORE UPDATE ON adjudicator_history
        BEGIN SELECT RAISE(ABORT, 'decision journal is append-only'); END
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS adjudicator_history_no_delete
        BEFORE DELETE ON adjudicator_history
        BEGIN SELECT RAISE(ABORT, 'decision journal is append-only'); END
    """)


def _verify_chain_connection(db: sqlite3.Connection) -> tuple[bool, int, int | None]:
    """Verify the current transaction's journal before appending a new record."""
    previous = ""
    rows = db.execute("SELECT * FROM adjudicator_history ORDER BY id ASC").fetchall()
    for row in rows:
        if row["previous_hash"] != previous:
            return False, len(rows), int(row["id"])
        expected = _canonical_hash(_record_from_row(row), previous)
        if row["record_hash"] != expected:
            return False, len(rows), int(row["id"])
        previous = expected
    return True, len(rows), None


def save_snapshot(
    *,
    symbol: str,
    timeframe: str,
    timestamp: datetime,
    price: float,
    context: dict[str, Any],
    specialists: tuple[Any, ...],
    decision: AdjudicatorDecision,
    specialist_execution_ms: dict[str, float] | None = None,
    database: str | Path = DEFAULT_DATABASE,
) -> int:
    if str(database) != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(database), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        _ensure_schema(db)
        chain_valid, _, broken_id = _verify_chain_connection(db)
        if not chain_valid:
            raise ValueError(
                f"decision journal integrity failure at record {broken_id}; append rejected"
            )
        execution = specialist_execution_ms
        if execution is not None:
            names = [item.agent for item in specialists]
            if (
                not isinstance(execution, dict)
                or set(execution) != set(names)
                or len(names) != len(set(names))
            ):
                raise ValueError(
                    "specialist execution telemetry must exactly match the unique specialist roster"
                )
            for name, duration in execution.items():
                if (
                    isinstance(duration, bool)
                    or not isinstance(duration, (int, float))
                    or not isfinite(float(duration))
                    or duration < 0
                ):
                    raise ValueError(f"invalid specialist execution duration: {name}")
        specialist_payload = [
            {
                "agent": r.agent,
                "side": r.side.value,
                "score": float(r.score),
                "eligible": bool(r.eligible),
                "veto": bool(r.veto),
                "reasons": list(r.reasons),
                **(
                    {"execution_ms": round(float(execution[r.agent]), 3)}
                    if execution is not None
                    else {}
                ),
            }
            for r in specialists
        ]
        safe_context = {
            k: v for k, v in context.items() if isinstance(v, (str, int, float, bool)) or v is None
        }
        payload = {
            "side": decision.side,
            "confidence": decision.confidence,
            "status": decision.status,
            "evidence_for": decision.evidence_for,
            "evidence_against": decision.evidence_against,
            "report": decision.report,
            "reasoning": decision.reasoning,
            "scope": decision.scope,
        }
        recorded_at = datetime.now(UTC).isoformat()
        symbol_normalized = symbol.upper()
        context_json = json.dumps(safe_context, ensure_ascii=False, sort_keys=True, allow_nan=False)
        specialists_json = json.dumps(specialist_payload, ensure_ascii=False, allow_nan=False)
        decision_json = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        next_id = int(
            db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM adjudicator_history").fetchone()[0]
        )
        last = db.execute(
            "SELECT record_hash FROM adjudicator_history ORDER BY id DESC LIMIT 1"
        ).fetchone()
        previous_hash = last["record_hash"] if last else ""
        record = {
            "id": next_id,
            "symbol": symbol_normalized,
            "timeframe": timeframe,
            "timestamp": timestamp.isoformat(),
            "price": float(price),
            "context_json": context_json,
            "specialists_json": specialists_json,
            "decision_json": decision_json,
            "recorded_at": recorded_at,
        }
        digest = _canonical_hash(record, previous_hash)
        cur = db.execute(
            """INSERT INTO adjudicator_history
            (id,symbol,timeframe,timestamp,price,context_json,specialists_json,decision_json,
             recorded_at,previous_hash,record_hash)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                next_id,
                symbol_normalized,
                timeframe,
                timestamp.isoformat(),
                float(price),
                context_json,
                specialists_json,
                decision_json,
                recorded_at,
                previous_hash,
                digest,
            ),
        )
        db.commit()
        return int(cur.lastrowid)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def recent_history(
    *,
    symbol: str | None = None,
    limit: int = 100,
    database: str | Path = DEFAULT_DATABASE,
) -> list[dict[str, Any]]:
    if limit < 1 or limit > 10000:
        raise ValueError("limit must be between 1 and 10000")
    if not Path(database).exists():
        return []
    db = sqlite3.connect(str(database), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        if symbol:
            rows = db.execute(
                "SELECT * FROM adjudicator_history WHERE symbol=? ORDER BY id DESC LIMIT ?",
                (symbol.upper(), limit),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM adjudicator_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        db.close()


def verify_history(database: str | Path = DEFAULT_DATABASE) -> dict[str, Any]:
    """Verify the hash chain without modifying the archive."""
    if not Path(database).exists():
        return {"valid": True, "checked": 0, "broken_id": None, "reason": "archive_missing"}
    db = sqlite3.connect(str(database), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        table = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='adjudicator_history'"
        ).fetchone()
        if not table:
            return {"valid": True, "checked": 0, "broken_id": None, "reason": "archive_missing"}
        columns = {row[1] for row in db.execute("PRAGMA table_info(adjudicator_history)")}
        if not {"previous_hash", "record_hash"}.issubset(columns):
            return {"valid": None, "checked": 0, "broken_id": None, "reason": "not_initialized"}
        rows = db.execute("SELECT * FROM adjudicator_history ORDER BY id ASC").fetchall()
        previous = ""
        for row in rows:
            if row["previous_hash"] != previous:
                return {
                    "valid": False,
                    "checked": 0,
                    "broken_id": row["id"],
                    "reason": "previous_hash_mismatch",
                }
            expected = _canonical_hash(_record_from_row(row), previous)
            if row["record_hash"] != expected:
                return {
                    "valid": False,
                    "checked": 0,
                    "broken_id": row["id"],
                    "reason": "record_hash_mismatch",
                }
            previous = expected
        return {"valid": True, "checked": len(rows), "broken_id": None, "reason": "ok"}
    finally:
        db.close()


_ENGINE_OUTPUT_FIELDS = (
    "history_id",
    "analysis_run_id",
    "input_sha256",
    "output_sha256",
    "directional_json",
    "scenarios_json",
    "recorded_at",
)


def _enum_text(value: Any) -> Any:
    return getattr(value, "value", value)


def _directional_output_payload(signal: Any) -> dict[str, Any]:
    """Serialize the real directional engine result without adding derived fields."""
    timestamp = getattr(signal, "timestamp", None)
    if hasattr(timestamp, "isoformat"):
        timestamp = timestamp.isoformat()
    return {
        "symbol": str(getattr(signal, "symbol", "")),
        "timeframe": str(getattr(signal, "timeframe", "")),
        "timestamp": timestamp,
        "direction": _enum_text(getattr(signal, "direction", None)),
        "confidence": getattr(signal, "confidence", None),
        "entry_price": getattr(signal, "entry_price", None),
        "stop_loss": getattr(signal, "stop_loss", None),
        "take_profit": getattr(signal, "take_profit", None),
        "reasons": list(getattr(signal, "reasons", ()) or ()),
        "valid": bool(getattr(signal, "valid", False)),
        "kind": "DIRECTIONAL_SIGNAL",
    }


def _scenario_plan_payload(plan: Any) -> dict[str, Any]:
    fields = (
        "side",
        "entry",
        "stop_loss",
        "take_profit_1",
        "take_profit_2",
        "atr",
        "stop_distance",
        "stop_distance_pct",
        "reward_risk",
        "notional",
        "quantity",
        "risk_quote",
        "status",
        "setup_name",
        "conditions",
    )
    payload = {key: _enum_text(getattr(plan, key, None)) for key in fields}
    if payload["conditions"] is not None:
        payload["conditions"] = list(payload["conditions"])
    return payload


def _scenarios_output_payload(scenarios: Any | None) -> dict[str, Any] | None:
    if scenarios is None:
        return None
    candidate = _enum_text(getattr(scenarios, "candidate", None))
    return {
        "long": _scenario_plan_payload(scenarios.long),
        "short": _scenario_plan_payload(scenarios.short),
        "setup_status": getattr(scenarios, "setup_status", "UNKNOWN"),
        "setup_name": getattr(scenarios, "setup_name", "UNKNOWN"),
        "candidate": candidate,
        "diagnostics": list(getattr(scenarios, "diagnostics", ()) or ()),
        "kind": "NON_AUTHORIZING_SCENARIO_PLANS",
    }


def _ensure_engine_output_schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS adjudicator_engine_outputs (
            history_id INTEGER PRIMARY KEY,
            analysis_run_id TEXT NOT NULL UNIQUE,
            input_sha256 TEXT NOT NULL,
            output_sha256 TEXT NOT NULL,
            directional_json TEXT NOT NULL,
            scenarios_json TEXT,
            recorded_at TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            record_hash TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS adjudicator_engine_outputs_no_update
        BEFORE UPDATE ON adjudicator_engine_outputs
        BEGIN SELECT RAISE(ABORT, 'engine output journal is append-only'); END
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS adjudicator_engine_outputs_no_delete
        BEFORE DELETE ON adjudicator_engine_outputs
        BEGIN SELECT RAISE(ABORT, 'engine output journal is append-only'); END
    """)


def _verify_engine_output_chain(db: sqlite3.Connection) -> tuple[bool, int | None]:
    previous = ""
    rows = db.execute("SELECT * FROM adjudicator_engine_outputs ORDER BY history_id ASC").fetchall()
    for row in rows:
        record = {field: row[field] for field in _ENGINE_OUTPUT_FIELDS}
        if row["previous_hash"] != previous or row["record_hash"] != _canonical_hash(
            record, previous
        ):
            return False, int(row["history_id"])
        previous = row["record_hash"]
    return True, None


def save_engine_outputs(
    *,
    history_id: int,
    analysis_run_id: str,
    input_sha256: str,
    output_sha256: str,
    directional_signal: Any,
    scenarios: Any | None,
    database: str | Path = DEFAULT_DATABASE,
) -> int:
    """Append actual signal/scenario engine outputs linked to one adjudicator record.

    This is research telemetry only. It never authorizes or submits an order.
    Existing adjudicator rows and their original hash chain are left untouched.
    """
    if isinstance(history_id, bool) or not isinstance(history_id, int) or history_id < 1:
        raise ValueError("history_id must be a positive integer")
    if not isinstance(analysis_run_id, str) or not analysis_run_id.strip():
        raise ValueError("analysis_run_id is required")
    for value, name in ((input_sha256, "input_sha256"), (output_sha256, "output_sha256")):
        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(ch not in "0123456789abcdef" for ch in value.lower())
        ):
            raise ValueError(f"{name} must be a 64-character SHA-256 hex digest")
    directional_json = json.dumps(
        _directional_output_payload(directional_signal),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    scenario_payload = _scenarios_output_payload(scenarios)
    scenarios_json = (
        None
        if scenario_payload is None
        else json.dumps(
            scenario_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    )
    recorded_at = datetime.now(UTC).isoformat()
    record = {
        "history_id": history_id,
        "analysis_run_id": analysis_run_id,
        "input_sha256": input_sha256.lower(),
        "output_sha256": output_sha256.lower(),
        "directional_json": directional_json,
        "scenarios_json": scenarios_json,
        "recorded_at": recorded_at,
    }
    if str(database) != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(database), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        if (
            db.execute("SELECT 1 FROM adjudicator_history WHERE id=?", (history_id,)).fetchone()
            is None
        ):
            raise ValueError(f"adjudicator history row does not exist: {history_id}")
        _ensure_engine_output_schema(db)
        existing = db.execute(
            "SELECT * FROM adjudicator_engine_outputs WHERE history_id=? OR analysis_run_id=?",
            (history_id, analysis_run_id),
        ).fetchone()
        if existing is not None:
            existing_record = {field: existing[field] for field in _ENGINE_OUTPUT_FIELDS}
            if all(existing_record[key] == record[key] for key in _ENGINE_OUTPUT_FIELDS[:-1]):
                db.commit()
                return history_id
            raise ValueError("conflicting engine output already exists for this analysis run")
        valid, broken_id = _verify_engine_output_chain(db)
        if not valid:
            raise ValueError(
                f"engine output journal integrity failure at history {broken_id}; append rejected"
            )
        previous_row = db.execute(
            "SELECT record_hash FROM adjudicator_engine_outputs ORDER BY history_id DESC LIMIT 1"
        ).fetchone()
        previous_hash = previous_row["record_hash"] if previous_row else ""
        digest = _canonical_hash(record, previous_hash)
        db.execute(
            """
            INSERT INTO adjudicator_engine_outputs(
                history_id,analysis_run_id,input_sha256,output_sha256,directional_json,
                scenarios_json,recorded_at,previous_hash,record_hash
            ) VALUES(?,?,?,?,?,?,?,?,?)
        """,
            (
                history_id,
                analysis_run_id,
                input_sha256.lower(),
                output_sha256.lower(),
                directional_json,
                scenarios_json,
                recorded_at,
                previous_hash,
                digest,
            ),
        )
        db.commit()
        return history_id
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
