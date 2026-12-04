"""Read-only storage capacity diagnostics for Android research runtime."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def storage_health(root: str | Path, *, database_relative: str = "runtime/state/research_90d_clean.sqlite3",
                   warning_free_bytes: int = 2 * 1024**3,
                   critical_free_bytes: int = 512 * 1024**2) -> dict[str, Any]:
    """Report filesystem and research DB footprint without modifying any files."""
    base = Path(root).expanduser().resolve()
    if warning_free_bytes <= critical_free_bytes or critical_free_bytes <= 0:
        raise ValueError("storage thresholds must be positive and warning must exceed critical")
    stats = os.statvfs(base)
    total = int(stats.f_blocks * stats.f_frsize)
    free = int(stats.f_bavail * stats.f_frsize)
    used = max(0, total - int(stats.f_bfree * stats.f_frsize))
    database = base / database_relative
    wal = Path(str(database) + "-wal")
    shm = Path(str(database) + "-shm")
    sizes = {
        "database_bytes": database.stat().st_size if database.is_file() else 0,
        "wal_bytes": wal.stat().st_size if wal.is_file() else 0,
        "shm_bytes": shm.stat().st_size if shm.is_file() else 0,
    }
    status = "CRITICAL" if free < critical_free_bytes else ("WARNING" if free < warning_free_bytes else "HEALTHY")
    return {
        "status": status,
        "mount_total_bytes": total,
        "mount_used_bytes": used,
        "mount_free_bytes": free,
        "mount_used_percent": round(100.0 * used / total, 2) if total else None,
        **sizes,
        "critical_free_bytes": critical_free_bytes,
        "warning_free_bytes": warning_free_bytes,
        "research_writes_allowed": status == "HEALTHY",
        "recommended_action": "PAUSE_RESEARCH_WRITERS" if status == "CRITICAL" else (
            "REDUCE_CAPTURE_RATE_AND_MONITOR" if status == "WARNING" else "NORMAL_CAPTURE_ALLOWED"),
        "read_only": True,
    }
