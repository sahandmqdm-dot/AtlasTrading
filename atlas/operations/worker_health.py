"""Read-only health summaries for Atlas background research workers."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def read_worker_health(path: str | Path, *, stale_after_seconds: int,
                       now: datetime | None = None) -> dict[str, Any]:
    """Read an atomic worker heartbeat without treating missing data as healthy."""
    if isinstance(stale_after_seconds, bool) or not isinstance(stale_after_seconds, int) or stale_after_seconds < 1:
        raise ValueError("stale_after_seconds must be a positive integer")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    result: dict[str, Any] = {
        "status": "UNKNOWN", "age_seconds": None,
        "stale_after_seconds": stale_after_seconds,
        "last_at": None, "cycle": None, "pid": None,
        "resolved": None, "pending_before": None,
        "fetch_error_count": None, "failed_provider_markets": None,
        "execution_authorized": False,
    }
    target = Path(path)
    if not target.is_file():
        result["reason"] = "HEARTBEAT_MISSING"
        return result
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("heartbeat root must be an object")
        stamp = datetime.fromisoformat(str(raw.get("at", "")))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("heartbeat timestamp must be timezone-aware")
        age = (current.astimezone(UTC) - stamp.astimezone(UTC)).total_seconds()
        if age < -30:
            result.update(status="INVALID", reason="HEARTBEAT_FROM_FUTURE")
            return result
        result.update({
            "last_at": stamp.astimezone(UTC).isoformat(),
            "age_seconds": round(max(0.0, age), 1),
            "cycle": raw.get("cycle") if isinstance(raw.get("cycle"), int) else None,
            "pid": raw.get("pid") if isinstance(raw.get("pid"), int) else None,
            "resolved": raw.get("resolved") if isinstance(raw.get("resolved"), int) else None,
            "pending_before": raw.get("pending_before") if isinstance(raw.get("pending_before"), int) else None,
            "fetch_error_count": raw.get("fetch_error_count") if isinstance(raw.get("fetch_error_count"), int) else 0,
            "failed_provider_markets": raw.get("failed_provider_markets") if isinstance(raw.get("failed_provider_markets"), int) else 0,
            "execution_authorized": raw.get("execution_authorized") is True,
        })
        worker_status = str(raw.get("status", "")).upper()
        if worker_status == "STOPPED":
            result.update(status="STOPPED", reason="WORKER_STOPPED")
        elif age > stale_after_seconds:
            result.update(status="STALE", reason="HEARTBEAT_TOO_OLD")
        elif worker_status not in {"STARTED", "CYCLE_COMPLETE"}:
            result.update(status="INVALID", reason="UNKNOWN_WORKER_STATE")
        elif raw.get("mode") == "error":
            result.update(status="DEGRADED", reason="LAST_CYCLE_FAILED")
        elif result["fetch_error_count"] or result["failed_provider_markets"]:
            result.update(status="DEGRADED", reason="PROVIDER_FAILURES")
        elif worker_status == "STARTED":
            result.update(status="STARTING", reason="AWAITING_FIRST_CYCLE")
        else:
            result.update(status="RUNNING", reason=None)
        return result
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
        result.update(status="INVALID", reason=f"HEARTBEAT_INVALID:{type(exc).__name__}")
        return result
