#!/usr/bin/env python3
"""Read-only integrity and restart-recovery audit for the local paper ledger."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def audit(database: str | Path) -> dict:
    path = Path(database).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"paper ledger not found: {path}")
    uri = f"file:{path.as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        integrity_rows = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"paper_positions", "paper_events"}
        missing = sorted(required - tables)
        if missing:
            raise RuntimeError(f"paper ledger schema missing tables: {missing}")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(paper_positions)")}
        if "signal_id" not in columns:
            raise RuntimeError("paper ledger schema lacks signal_id; restart current Atlas runtime to migrate")
        counts = connection.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN status='OPEN' THEN 1 ELSE 0 END) AS open_count, "
            "SUM(CASE WHEN status='CLOSED' THEN 1 ELSE 0 END) AS closed_count, "
            "SUM(CASE WHEN signal_id IS NULL THEN 1 ELSE 0 END) AS legacy_without_signal_id "
            "FROM paper_positions"
        ).fetchone()
        duplicate_signal_ids = connection.execute(
            "SELECT COUNT(*) FROM (SELECT signal_id FROM paper_positions "
            "WHERE signal_id IS NOT NULL GROUP BY signal_id HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        duplicate_open_symbols = connection.execute(
            "SELECT COUNT(*) FROM (SELECT symbol FROM paper_positions "
            "WHERE status='OPEN' GROUP BY symbol HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        orphan_events = connection.execute(
            "SELECT COUNT(*) FROM paper_events e LEFT JOIN paper_positions p "
            "ON p.id=e.position_id WHERE e.position_id IS NOT NULL AND p.id IS NULL"
        ).fetchone()[0]
        indexes = {row["name"] for row in connection.execute("PRAGMA index_list(paper_positions)")}
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        synchronous = connection.execute("PRAGMA synchronous").fetchone()[0]
        foreign_keys_enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        foreign_key_violations = len(list(connection.execute("PRAGMA foreign_key_check")))
        checks = {
            "integrity_check": integrity_rows == ["ok"],
            "signal_id_unique_index": "paper_signal_id_unique" in indexes,
            "no_duplicate_signal_ids": duplicate_signal_ids == 0,
            "no_duplicate_open_symbols": duplicate_open_symbols == 0,
            "no_orphan_events": orphan_events == 0,
            "no_foreign_key_violations": foreign_key_violations == 0,
            "foreign_keys_enabled_for_audit": foreign_keys_enabled,
        }
        return {
            "database": str(path),
            "read_only": True,
            "journal_mode": journal_mode,
            "synchronous_level": int(synchronous),
            "foreign_keys_enabled_for_audit": foreign_keys_enabled,
            "counts": {key: int(counts[key] or 0) for key in counts.keys()},
            "legacy_rows_without_signal_id": int(counts["legacy_without_signal_id"] or 0),
            "duplicate_signal_id_groups": int(duplicate_signal_ids),
            "duplicate_open_symbols": int(duplicate_open_symbols),
            "orphan_events": int(orphan_events),
            "foreign_key_violations": int(foreign_key_violations),
            "checks": checks,
            "passed": all(checks.values()),
        }
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="runtime/paper_ledger.sqlite3")
    args = parser.parse_args()
    result = audit(args.db)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
