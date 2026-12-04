#!/usr/bin/env python3
"""Persist Ramzinex public spot L2 snapshots into the research DB without treating them as futures data."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.research.ohlcv_store import OHLCVDatasetStore

STOP = False
SOURCE = "ramzinex_spot"


def _stop(_signum, _frame):
    global STOP
    STOP = True


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


def normalize_record(record: dict, *, max_age_seconds: float = 10.0) -> tuple[dict, dict]:
    """Return a validated store row and provenance metadata for one raw JSONL record."""
    if not isinstance(record, dict) or record.get("status") != "OK":
        raise ValueError("only successful Ramzinex snapshots can be persisted")
    symbol = str(record.get("symbol", "")).strip().upper()
    if not symbol or not symbol.isalnum():
        raise ValueError("invalid symbol")
    book = record.get("order_book")
    if not isinstance(book, dict):
        raise ValueError("missing order_book")
    received_at = _parse_utc(book.get("retrieved_at") or record.get("timestamp"))
    bids_raw, asks_raw = book.get("bids"), book.get("asks")
    if not isinstance(bids_raw, list) or not isinstance(asks_raw, list):
        raise ValueError("missing L2 sides")

    def side_levels(rows):
        result = []
        stamps = []
        for level in rows:
            if not isinstance(level, dict):
                raise ValueError("malformed L2 level")
            result.append([str(level["price"]), str(level["amount"])])
            stamp = level.get("timestamp_ms")
            if stamp is not None:
                stamp = int(stamp)
                if stamp <= 0:
                    raise ValueError("invalid exchange timestamp")
                stamps.append(stamp)
        return result, stamps

    bids, bid_stamps = side_levels(bids_raw)
    asks, ask_stamps = side_levels(asks_raw)
    # Older JSONL files may predate provider-side best-price ordering.
    bids.sort(key=lambda level: float(level[0]), reverse=True)
    asks.sort(key=lambda level: float(level[0]))
    all_stamps = bid_stamps + ask_stamps
    # These are per-order timestamps, not a verified exchange timestamp for
    # the complete book snapshot. Do not infer snapshot freshness from them.
    processing_at = datetime.now(UTC)
    quality = "SNAPSHOT_TIMESTAMP_UNAVAILABLE"
    age_seconds = None

    store_row = {
        "symbol": symbol,
        "timestamp": received_at,
        "source": SOURCE,
        "bids": bids,
        "asks": asks,
    }
    metadata = {
        "symbol": symbol,
        "receive_ts": received_at.isoformat(),
        "source": SOURCE,
        "exchange_ts_ms": None,
        "processing_ts": processing_at.isoformat(),
        "exchange_timestamp_quality": quality,
        "exchange_age_seconds": age_seconds,
        "level_timestamp_count": len(all_stamps),
        "level_timestamp_min_ms": min(all_stamps) if all_stamps else None,
        "level_timestamp_max_ms": max(all_stamps) if all_stamps else None,
        "sequence_id": None,
        "sequence_quality": "NOT_PROVIDED_BY_REST_ENDPOINT",
        "execution_authorized": False,
        "market_scope": "SPOT_SHADOW_ONLY_NOT_FUTURES_EXECUTION_EVIDENCE",
    }
    return store_row, metadata


def _init_metadata(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path, timeout=10) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS order_book_snapshot_metadata (
            symbol TEXT NOT NULL,
            receive_ts TEXT NOT NULL,
            source TEXT NOT NULL,
            exchange_ts_ms INTEGER,
            processing_ts TEXT NOT NULL,
            exchange_timestamp_quality TEXT NOT NULL,
            exchange_age_seconds REAL,
            level_timestamp_count INTEGER NOT NULL,
            level_timestamp_min_ms INTEGER,
            level_timestamp_max_ms INTEGER,
            sequence_id TEXT,
            sequence_quality TEXT NOT NULL,
            market_scope TEXT NOT NULL,
            execution_authorized INTEGER NOT NULL CHECK(execution_authorized=0),
            PRIMARY KEY(symbol, receive_ts, source)
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS idx_order_book_metadata_quality
            ON order_book_snapshot_metadata(source, exchange_timestamp_quality, receive_ts)""")
        db.execute("UPDATE order_book_snapshot_metadata SET exchange_ts_ms=NULL, exchange_age_seconds=NULL, exchange_timestamp_quality='SNAPSHOT_TIMESTAMP_UNAVAILABLE' WHERE source='ramzinex_spot'")


def persist_record(store: OHLCVDatasetStore, db_path: Path, record: dict) -> str:
    store_row, metadata = normalize_record(record)
    added = store.add_order_book_l2_snapshot(store_row)
    with sqlite3.connect(db_path, timeout=10) as db:
        old = db.execute(
            "SELECT exchange_ts_ms, exchange_timestamp_quality, level_timestamp_count "
            "FROM order_book_snapshot_metadata WHERE symbol=? AND receive_ts=? AND source=?",
            (metadata["symbol"], metadata["receive_ts"], metadata["source"]),
        ).fetchone()
        expected = (metadata["level_timestamp_count"],)
        if old is not None and tuple(old)[2:] != expected:
            raise ValueError("conflicting level-timestamp metadata for existing L2 snapshot")
        db.execute("""INSERT OR IGNORE INTO order_book_snapshot_metadata
            (symbol,receive_ts,source,exchange_ts_ms,processing_ts,exchange_timestamp_quality,
             exchange_age_seconds,level_timestamp_count,level_timestamp_min_ms,level_timestamp_max_ms,
             sequence_id,sequence_quality,market_scope,execution_authorized)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (metadata["symbol"], metadata["receive_ts"], metadata["source"], metadata["exchange_ts_ms"],
             metadata["processing_ts"], metadata["exchange_timestamp_quality"], metadata["exchange_age_seconds"],
             metadata["level_timestamp_count"], metadata["level_timestamp_min_ms"], metadata["level_timestamp_max_ms"],
             metadata["sequence_id"], metadata["sequence_quality"], metadata["market_scope"]))
    return "inserted" if added else "already_present"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", default=str(ROOT / "runtime/state/ramzinex_shadow"))
    parser.add_argument("--database", default=str(ROOT / "runtime/state/research_90d_clean.sqlite3"))
    parser.add_argument("--interval-seconds", type=int, default=10)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.interval_seconds < 3:
        parser.error("--interval-seconds must be >=3")

    input_dir, db_path = Path(args.input_dir), Path(args.database)
    input_dir.mkdir(parents=True, exist_ok=True)
    state_dir = ROOT / "runtime/state"
    state_dir.mkdir(parents=True, exist_ok=True)
    lock = open(state_dir / "ramzinex-l2-persist.lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"status": "already_running"}), flush=True)
        return 3

    state_path = state_dir / "ramzinex-l2-persist-state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    except (OSError, json.JSONDecodeError):
        state = {}
    store = OHLCVDatasetStore(db_path)
    _init_metadata(db_path)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    cycle = 0
    try:
        while not STOP:
            cycle += 1
            added = duplicates = errors = skipped_non_ok = 0
            files = sorted(input_dir.glob("ramzinex-shadow-*.jsonl"))
            for path in files:
                if STOP:
                    break
                key = path.name
                offset = int(state.get(key, 0))
                size = path.stat().st_size
                if offset > size:
                    offset = 0
                with path.open("rb") as handle:
                    handle.seek(offset)
                    while not STOP:
                        start = handle.tell()
                        line = handle.readline()
                        if not line or not line.endswith(b"\n"):
                            break
                        try:
                            record = json.loads(line.decode("utf-8"))
                            if not isinstance(record, dict) or record.get("status") != "OK":
                                skipped_non_ok += 1
                                continue
                            result = persist_record(store, db_path, record)
                            if result == "inserted":
                                added += 1
                            else:
                                duplicates += 1
                        except Exception as exc:
                            errors += 1
                            print(json.dumps({"status": "record_error", "file": key, "offset": start,
                                              "error": f"{type(exc).__name__}: {str(exc)[:160]}"}), flush=True)
                        state[key] = handle.tell()
                # Persist the cursor only after the record processing attempt has completed.
                state_path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
            print(json.dumps({"status": "cycle_complete", "cycle": cycle, "files": len(files),
                              "inserted_l2_snapshots": added, "duplicates": duplicates,
                              "skipped_non_ok": skipped_non_ok, "errors": errors,
                              "database": str(db_path),
                              "execution_authorized": False}), flush=True)
            if args.once or STOP:
                break
            time.sleep(args.interval_seconds)
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
