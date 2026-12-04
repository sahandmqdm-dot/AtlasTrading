"""Persistent adjudicator research snapshots with a tamper-evident hash chain."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.analysis.final_adjudicator import AdjudicatorDecision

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

    db.execute("CREATE INDEX IF NOT EXISTS idx_adjudicator_identity ON adjudicator_history(symbol,timeframe,timestamp)")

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
    database: str | Path = "runtime/decision_history.sqlite3",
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
        # One immutable adjudicator snapshot per market candle and source venue.
        # Repeated dashboard/API polling must not inflate the journal with the
        # same stale or unchanged candle. Different providers remain distinct.
        provider_key = str(context.get("snapshot_provider") or "").strip().lower()
        existing_rows = db.execute(
            "SELECT id,context_json FROM adjudicator_history WHERE symbol=? AND timeframe=? AND timestamp=? ORDER BY id ASC",
            (symbol.upper(), timeframe, timestamp.isoformat()),
        ).fetchall()
        for existing in existing_rows:
            try:
                existing_context = json.loads(existing["context_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            existing_provider = str(existing_context.get("snapshot_provider") or "").strip().lower()
            if existing_provider == provider_key:
                db.commit()
                return int(existing["id"])
        specialist_payload = [
            {
                "agent": r.agent,
                "side": r.side.value,
                "score": float(r.score),
                "eligible": bool(r.eligible),
                "veto": bool(r.veto),
                "reasons": list(r.reasons),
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
    database: str | Path = "runtime/decision_history.sqlite3",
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


def verify_history(database: str | Path = "runtime/decision_history.sqlite3") -> dict[str, Any]:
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
