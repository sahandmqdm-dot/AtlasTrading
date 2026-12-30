#!/usr/bin/env python3
"""Read-only Nobitex Margin gap planner. Never creates batches or deletes events."""
from __future__ import annotations
import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "state/edge_events.sqlite3"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "NEARUSDT", "SOLUSDT", "XRPUSDT", "ZECUSDT")
KINDS = ("ORDERBOOK", "TRADE")


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timezone_required")
    return parsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--start", required=True, help="Inclusive ISO-8601 UTC timestamp")
    parser.add_argument("--end", required=True, help="Exclusive ISO-8601 UTC timestamp")
    parser.add_argument("--dry-run", action="store_true", required=True,
                        help="Required safety acknowledgement; this tool is read-only")
    args = parser.parse_args()
    start, end = parse_utc(args.start), parse_utc(args.end)
    if start >= end:
        parser.error("--start must be earlier than --end")
    db_path = Path(args.db).resolve()
    if not db_path.is_file():
        print(json.dumps({"status": "ERROR", "reason": "database_not_found"}))
        return 2

    uri = "file:" + db_path.as_posix() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        rows = conn.execute(
            """SELECT event_id,venue,symbol,market_type,kind,is_backfill,
                      observed_at,available_at,received_at,exchange_ts_ms,
                      snapshot_id,source,payload_json
               FROM market_events
               WHERE venue='nobitex' AND market_type='MARGIN'
                 AND symbol IN (?,?,?,?,?,?)
                 AND kind IN ('ORDERBOOK','TRADE')
                 AND received_at>=? AND received_at<?
               ORDER BY received_at,event_id""",
            (*SYMBOLS, start.isoformat(), end.isoformat()),
        ).fetchall()
    finally:
        conn.close()

    eligible = []
    rejected = Counter()
    for row in rows:
        reasons = []
        if int(row["is_backfill"] or 0) != 0:
            reasons.append("BACKFILL")
        if not row["source"]:
            reasons.append("SOURCE_MISSING")
        if row["exchange_ts_ms"] is None:
            reasons.append("EXCHANGE_TIMESTAMP_MISSING")
        if row["kind"] == "ORDERBOOK" and not row["snapshot_id"]:
            reasons.append("SNAPSHOT_ID_MISSING")
        try:
            observed = parse_utc(row["observed_at"])
            available = parse_utc(row["available_at"])
            received = parse_utc(row["received_at"])
            if not observed <= available <= received:
                reasons.append("PIT_ORDER_INVALID")
        except (TypeError, ValueError):
            reasons.append("PIT_TIMESTAMP_INVALID")
        try:
            json.loads(row["payload_json"])
        except (TypeError, json.JSONDecodeError):
            reasons.append("PAYLOAD_JSON_INVALID")
        if reasons:
            rejected.update(reasons)
        else:
            eligible.append(row)

    ids = sorted(row["event_id"] for row in eligible)
    digest = hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()
    counts = Counter((row["symbol"], row["kind"]) for row in eligible)
    summary = {
        "status": "DRY_RUN_ONLY",
        "database": str(db_path),
        "window_start_inclusive": start.isoformat(),
        "window_end_exclusive": end.isoformat(),
        "scope": {"venue": "nobitex", "market_type": "MARGIN",
                  "symbols": list(SYMBOLS), "kinds": list(KINDS)},
        "window_rows": len(rows),
        "eligible_event_count": len(eligible),
        "rejected_event_count": len(rows) - len(eligible),
        "rejection_reasons": dict(sorted(rejected.items())),
        "eligible_by_symbol_kind": {
            symbol + "/" + kind: counts[(symbol, kind)]
            for symbol in SYMBOLS for kind in KINDS
        },
        "sorted_event_ids_sha256": digest,
        "read_only": True,
        "transfer_performed": False,
        "source_rows_deleted": False,
        "approval_consumed": False,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())