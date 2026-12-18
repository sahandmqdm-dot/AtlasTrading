"""Independent append-only checkpoints for the decision journal hash head."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.analysis.decision_history import verify_history


def _hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()


def create_checkpoint(
    *,
    journal_db: str | Path = "runtime/decision_history.sqlite3",
    checkpoint_file: str | Path = "runtime/audit_checkpoints.jsonl",
) -> dict[str, Any]:
    """Append an independently stored checkpoint only for a verified journal."""
    integrity = verify_history(journal_db)
    if integrity.get("valid") is not True or integrity.get("reason") != "ok":
        raise ValueError(f"journal integrity check failed: {integrity}")
    db = sqlite3.connect(str(journal_db))
    try:
        head = db.execute(
            "SELECT id, record_hash FROM adjudicator_history ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error as exc:
        raise ValueError("journal head unavailable") from exc
    finally:
        db.close()
    if not head:
        raise ValueError("cannot checkpoint an empty journal")
    target = Path(checkpoint_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    previous_checkpoint_hash = ""
    if target.exists():
        verification = verify_checkpoints(target)
        if verification.get("valid") is not True:
            raise ValueError(f"checkpoint chain integrity failure: {verification}")
        lines = [line for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            last = json.loads(lines[-1])
            previous_checkpoint_hash = last["checkpoint_hash"]
    payload = {
        "created_at": datetime.now(UTC).isoformat(),
        "journal_db": str(Path(journal_db).resolve()),
        "journal_records": int(integrity["checked"]),
        "journal_head_id": int(head[0]),
        "journal_head_hash": str(head[1]),
        "previous_checkpoint_hash": previous_checkpoint_hash,
    }
    record = {**payload, "checkpoint_hash": _hash(payload)}
    with target.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(
            json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        )
        stream.flush()
    return record


def verify_checkpoints(
    checkpoint_file: str | Path = "runtime/audit_checkpoints.jsonl",
) -> dict[str, Any]:
    target = Path(checkpoint_file)
    if not target.exists():
        return {"valid": True, "checked": 0, "reason": "checkpoint_file_missing"}
    previous = ""
    count = 0
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        payload = {k: v for k, v in record.items() if k != "checkpoint_hash"}
        if record.get("previous_checkpoint_hash") != previous:
            return {
                "valid": False,
                "checked": count,
                "broken_checkpoint": count + 1,
                "reason": "previous_hash_mismatch",
            }
        digest = _hash(payload)
        if record.get("checkpoint_hash") != digest:
            return {
                "valid": False,
                "checked": count,
                "broken_checkpoint": count + 1,
                "reason": "record_hash_mismatch",
            }
        previous = digest
        count += 1
    return {"valid": True, "checked": count, "reason": "ok", "head_hash": previous}
