#!/usr/bin/env python3
"""Source-preserving, manifest-driven Nobitex Margin six-symbol incremental transfer.

The source SQLite database is opened read-only. ACK is verified before the
cutoff manifest advances. This script never deletes source events.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import sqlite3
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "state" / "edge_events.sqlite3"
DEFAULT_CUTOFFS = ROOT / "state" / "nobitex_margin6_transfer_cutoffs.json"
DEFAULT_ACK_STATE = ROOT / "state" / "nobitex_margin6_ack.sqlite3"
DEFAULT_OUT = ROOT / "spool" / "pit-margin-pilot"
DEFAULT_RECEIVER = "http://100.75.247.95:8790/v2/events"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "ZECUSDT", "SOLUSDT", "XRPUSDT", "NEARUSDT")
KINDS = ("INSTRUMENT", "ORDERBOOK", "SYMBOL_HEALTH", "TRADE")
OVERLAP_HOURS = 24
REQUIRED = {
    "event_id",
    "venue",
    "symbol",
    "market_type",
    "kind",
    "exchange_ts_ms",
    "received_at",
    "available_at",
    "observed_at",
    "source",
    "payload_json",
    "schema_version",
    "sequence",
    "snapshot_id",
    "is_backfill",
    "raw_payload_hash",
    "clock_authority_evidence_id",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_readback_hash(path: Path) -> str:
    h = hashlib.sha256()
    db = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        for event_id, payload_json in db.execute(
            "SELECT event_id,payload_json FROM market_events ORDER BY event_id"
        ):
            payload = json.loads(payload_json)
            canonical = json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            h.update(event_id.encode())
            h.update(bytes((0,)))
            h.update(canonical.encode())
            h.update(bytes((10,)))
    finally:
        db.close()
    return h.hexdigest()


def parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("naive_timestamp_not_allowed")
    return parsed


def load_cutoffs(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "atlas.nobitex.margin6.cursor.v1":
        raise ValueError("unsupported_cutoff_schema")
    return dict(data["cutoffs"])


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, sort_keys=True, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def export_snapshot(
    source_path: Path,
    cutoffs: dict,
    snapshot_path: Path,
    ack_state_path: Path,
    max_events_per_series: int,
) -> dict | None:
    if not ack_state_path.is_file():
        raise FileNotFoundError("ack_ledger_missing_fail_closed:" + str(ack_state_path))
    source_uri = f"file:{source_path.resolve().as_posix()}?mode=ro"
    src = sqlite3.connect(source_uri, uri=True, timeout=30)
    src.row_factory = sqlite3.Row
    dst = None
    try:
        src.execute("PRAGMA query_only=ON")
        ack_uri = f"file:{ack_state_path.resolve().as_posix()}?mode=ro"
        src.execute("ATTACH DATABASE ? AS transfer_state", (ack_uri,))
        src.execute("BEGIN")
        tables = {
            r[0] for r in src.execute("SELECT name FROM main.sqlite_master WHERE type='table'")
        }
        ack_tables = {
            r[0]
            for r in src.execute("SELECT name FROM transfer_state.sqlite_master WHERE type='table'")
        }
        if "market_events" not in tables:
            raise RuntimeError("market_events_table_missing")
        if "acked_event_ids" not in ack_tables:
            raise RuntimeError("ack_ledger_schema_missing")
        columns = [r[1] for r in src.execute("PRAGMA main.table_info(market_events)")]
        missing = REQUIRED - set(columns)
        if missing:
            raise RuntimeError("source_schema_missing:" + ",".join(sorted(missing)))
        create_sql = src.execute(
            "SELECT sql FROM main.sqlite_master WHERE type='table' AND name='market_events'"
        ).fetchone()[0]
        if snapshot_path.exists():
            raise FileExistsError(snapshot_path)
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(snapshot_path)
        dst.execute(create_sql)
        quoted_cols = ",".join('"' + c.replace('"', '""') + '"' for c in columns)
        placeholders = ",".join("?" for _ in columns)
        insert_sql = f"INSERT INTO market_events({quoted_cols}) VALUES({placeholders})"
        counts, maxima, ranges = {}, {}, {}
        event_ids = set()
        raw_hash_present = "raw_payload_hash" in columns
        clock_evidence_present = "clock_authority_evidence_id" in columns
        raw_hash_rows = 0
        clock_evidence_rows = 0
        for symbol in SYMBOLS:
            for kind in KINDS:
                key = f"{symbol}|{kind}"
                cutoff = cutoffs.get(key)
                if not cutoff:
                    raise ValueError("missing_cutoff:" + key)
                cutoff_dt = parse_ts(cutoff)
                lower_bound = (cutoff_dt - timedelta(hours=OVERLAP_HOURS)).isoformat()
                rows = src.execute(
                    """SELECT e.* FROM main.market_events AS e INDEXED BY ix_events_market_time
                       LEFT JOIN transfer_state.acked_event_ids AS a ON a.event_id=e.event_id
                       WHERE e.venue='nobitex' AND e.symbol=? AND e.market_type='MARGIN'
                         AND e.kind=? AND e.received_at>? AND a.event_id IS NULL
                       ORDER BY e.received_at,e.event_id LIMIT ?""",
                    (symbol, kind, lower_bound, int(max_events_per_series)),
                )
                n = 0
                first = last = None
                for row in rows:
                    d = dict(row)
                    if d["event_id"] in event_ids:
                        raise RuntimeError("duplicate_event_id_in_snapshot")
                    event_ids.add(d["event_id"])
                    if (d["venue"], d["symbol"], d["market_type"], d["kind"]) != (
                        "nobitex",
                        symbol,
                        "MARGIN",
                        kind,
                    ):
                        raise RuntimeError("scope_violation")
                    if int(d["is_backfill"] or 0) != 0:
                        raise RuntimeError("backfill_not_pit_eligible")
                    observed = parse_ts(d["observed_at"])
                    available = parse_ts(d["available_at"])
                    received = parse_ts(d["received_at"])
                    if not observed <= available <= received:
                        raise RuntimeError("timestamp_order_violation")
                    if kind == "ORDERBOOK" and not d["snapshot_id"]:
                        raise RuntimeError("orderbook_snapshot_id_missing")
                    raw_hash = d.get("raw_payload_hash")
                    if not isinstance(raw_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", raw_hash):
                        raise RuntimeError("raw_payload_hash_missing_or_invalid")
                    raw_hash_rows += 1
                    payload = json.loads(d["payload_json"])
                    evidence = (
                        payload.get("_clock_authority_evidence")
                        if isinstance(payload, dict)
                        else None
                    )
                    evidence_id = d.get("clock_authority_evidence_id")
                    if not isinstance(evidence, dict) or not isinstance(evidence_id, str):
                        raise TypeError("clock_authority_evidence_missing")
                    canonical_evidence = json.dumps(
                        evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                    )
                    expected_evidence_id = hashlib.sha256(
                        canonical_evidence.encode("utf-8")
                    ).hexdigest()
                    if evidence_id != expected_evidence_id:
                        raise RuntimeError("clock_authority_evidence_id_mismatch")
                    if (
                        evidence.get("schema") != "atlas.clock-authority.evidence.v1"
                        or evidence.get("trusted") is not True
                        or evidence.get("clock_source") != "chrony"
                        or evidence.get("leap_status") != "Normal"
                        or not evidence.get("selected_source")
                        or int(evidence.get("stratum") or 0) <= 0
                    ):
                        raise RuntimeError("clock_authority_evidence_untrusted")
                    for digest_field in ("tracking_output_sha256", "sources_output_sha256"):
                        digest = evidence.get(digest_field)
                        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                            raise RuntimeError("clock_authority_output_digest_invalid")
                    captured_at = parse_ts(evidence.get("captured_at_utc"))
                    evidence_age = (received - captured_at).total_seconds()
                    if evidence_age < -1 or evidence_age > 120:
                        raise RuntimeError("clock_authority_evidence_stale")
                    timestamp_metadata = payload.get("_timestamp_metadata", {})
                    if (
                        not isinstance(timestamp_metadata, dict)
                        or timestamp_metadata.get("clock_authority_evidence_id") != evidence_id
                        or timestamp_metadata.get("clock_authority_trusted") is not True
                        or timestamp_metadata.get("clock_authority_source")
                        != evidence.get("clock_source")
                        or int(timestamp_metadata.get("clock_authority_monotonic_ns") or 0) <= 0
                    ):
                        raise RuntimeError("clock_authority_metadata_binding_invalid")
                    clock_evidence_rows += 1
                    dst.execute(insert_sql, tuple(row))
                    n += 1
                    first = first or d["received_at"]
                    last = d["received_at"]
                counts[key] = n
                if n:
                    maxima[key] = last
                    ranges[key] = {"first_received_at": first, "last_received_at": last}
        if not event_ids:
            dst.close()
            dst = None
            snapshot_path.unlink(missing_ok=True)
            src.commit()
            return None
        dst.commit()
        check = dst.execute("PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError("snapshot_integrity_failed:" + str(check))
        dst.close()
        dst = None
        src.commit()
        readback_hash = canonical_readback_hash(snapshot_path)
        byte_count = snapshot_path.stat().st_size
        file_hash = sha256_file(snapshot_path)
        return {
            "event_count": len(event_ids),
            "counts_by_symbol_kind": counts,
            "ranges_by_symbol_kind": ranges,
            "max_received_at_by_symbol_kind": maxima,
            "raw_payload_hash_column_present": raw_hash_present,
            "raw_payload_hash_rows": raw_hash_rows,
            "clock_authority_evidence_column_present": clock_evidence_present,
            "clock_authority_evidence_rows": clock_evidence_rows,
            "selection_mode": "24H_OVERLAP_PLUS_UNACKNOWLEDGED_EVENT_ID_LEDGER",
            "overlap_hours": OVERLAP_HOURS,
            "max_events_per_series": int(max_events_per_series),
            "source_integrity": "NOT_FULL_CHECKED_LIVE_SOURCE",
            "snapshot_integrity": "ok",
            "readback_hash": readback_hash,
            "byte_count": byte_count,
            "sha256": file_hash,
        }
    finally:
        if dst is not None:
            dst.close()
        src.close()


def validate_ack(ack: dict, manifest: dict) -> dict:
    expected = {
        "status": "IMPORTED",
        "batch_id": manifest["batch_id"],
        "sha256": manifest["sha256"],
        "byte_count": manifest["byte_count"],
        "imported_event_count": manifest["event_count"],
        "readback_hash": manifest["readback_hash"],
    }
    for key, value in expected.items():
        if ack.get(key) != value:
            raise RuntimeError("ack_mismatch:" + key)
    parse_ts(ack["acknowledged_at"])
    return ack


def upload_snapshot(snapshot: Path, manifest: dict, receiver_url: str) -> dict:
    parsed = urlsplit(receiver_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "100.75.247.95"
        or parsed.port != 8790
        or parsed.path != "/v2/events"
    ):
        raise ValueError("receiver_endpoint_not_allowlisted")
    if not snapshot.is_file() or snapshot.stat().st_size != int(manifest["byte_count"]):
        raise RuntimeError("pending_snapshot_missing_or_size_mismatch")
    if sha256_file(snapshot) != manifest["sha256"]:
        raise RuntimeError("pending_snapshot_hash_mismatch")
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=900)
    try:
        conn.putrequest("POST", parsed.path)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(manifest["byte_count"]))
        conn.putheader("X-Batch-ID", manifest["batch_id"])
        conn.putheader("X-Content-SHA256", manifest["sha256"])
        conn.endheaders()
        with snapshot.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                conn.send(chunk)
        response = conn.getresponse()
        raw = response.read()
        if response.status != 200:
            raise RuntimeError(
                f"receiver_http_{response.status}:{raw[:1000].decode('utf-8', 'replace')}"
            )
        return validate_ack(json.loads(raw), manifest)
    finally:
        conn.close()


def advance_cutoffs(cutoffs_path: Path, manifest: dict, ack: dict) -> dict:
    cutoffs = load_cutoffs(cutoffs_path)
    for key, value in manifest["max_received_at_by_symbol_kind"].items():
        if key not in cutoffs:
            raise RuntimeError("cursor_key_missing:" + key)
        if parse_ts(value) > parse_ts(cutoffs[key]):
            cutoffs[key] = value
    atomic_json(
        cutoffs_path,
        {
            "schema": "atlas.nobitex.margin6.cursor.v1",
            "updated_at_utc": ack["acknowledged_at"],
            "cutoffs": cutoffs,
        },
    )
    return cutoffs


def pending_batches(out_dir: Path) -> list[tuple[Path, dict]]:
    pending = []
    for path in sorted(out_dir.glob("*.manifest.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("status") in {"SNAPSHOT_READY", "UPLOAD_PENDING"}:
            pending.append((path, manifest))
    return pending


def record_acknowledged_events(
    snapshot: Path, ack_state_path: Path, manifest: dict, ack: dict
) -> int:
    if not snapshot.is_file():
        raise RuntimeError("acknowledged_snapshot_missing")
    src = sqlite3.connect(f"file:{snapshot.resolve().as_posix()}?mode=ro", uri=True)
    try:
        event_ids = [r[0] for r in src.execute("SELECT event_id FROM market_events")]
    finally:
        src.close()
    if len(event_ids) != int(manifest["event_count"]) or len(set(event_ids)) != len(event_ids):
        raise RuntimeError("acknowledged_snapshot_event_count_mismatch")
    state = sqlite3.connect(ack_state_path, timeout=30)
    try:
        state.execute("PRAGMA journal_mode=WAL")
        state.execute("""CREATE TABLE IF NOT EXISTS acked_event_ids(
            event_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, acknowledged_at TEXT NOT NULL)""")
        state.execute(
            """CREATE TABLE IF NOT EXISTS transfer_batches(
                batch_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL,
                byte_count INTEGER NOT NULL, event_count INTEGER NOT NULL,
                readback_hash TEXT NOT NULL, acknowledged_at TEXT NOT NULL
            )"""
        )
        state.execute("BEGIN IMMEDIATE")
        state.executemany(
            "INSERT OR IGNORE INTO acked_event_ids("
            "event_id,batch_id,acknowledged_at) VALUES(?,?,?)",
            [(event_id, manifest["batch_id"], ack["acknowledged_at"]) for event_id in event_ids],
        )
        state.execute(
            "INSERT OR REPLACE INTO transfer_batches VALUES(?,?,?,?,?,?)",
            (
                manifest["batch_id"],
                manifest["sha256"],
                manifest["byte_count"],
                manifest["event_count"],
                manifest["readback_hash"],
                ack["acknowledged_at"],
            ),
        )
        state.commit()
        return len(event_ids)
    finally:
        state.close()


def finish_pending(
    manifest_path: Path, manifest: dict, cutoffs_path: Path, ack_state_path: Path, receiver_url: str
) -> dict:
    out_dir = manifest_path.parent
    batch_id = manifest["batch_id"]
    snapshot = out_dir / (batch_id + ".sqlite3")
    ack_path = out_dir / (batch_id + ".ack.json")
    if ack_path.is_file():
        ack = validate_ack(json.loads(ack_path.read_text(encoding="utf-8")), manifest)
    else:
        ack = upload_snapshot(snapshot, manifest, receiver_url)
        atomic_json(ack_path, ack)
    record_acknowledged_events(snapshot, ack_state_path, manifest, ack)
    advance_cutoffs(cutoffs_path, manifest, ack)
    manifest["status"] = "IMPORTED"
    manifest["acknowledgement"] = ack
    manifest["source_rows_deleted"] = 0
    atomic_json(manifest_path, manifest)
    return ack


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--cutoffs", type=Path, default=DEFAULT_CUTOFFS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--receiver", default=DEFAULT_RECEIVER)
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Import into canonical Windows Atlas; source rows are retained.",
    )
    parser.add_argument("--max-snapshot-bytes", type=int, default=450_000_000)
    parser.add_argument("--ack-state", type=Path, default=DEFAULT_ACK_STATE)
    parser.add_argument("--max-events-per-series", type=int, default=5000)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    load_cutoffs(args.cutoffs)

    pending = pending_batches(args.out)
    if len(pending) > 1:
        raise RuntimeError("multiple_pending_batches_fail_closed")
    if pending:
        manifest_path, manifest = pending[0]
        if not args.upload:
            print(
                json.dumps(
                    {
                        "status": "PENDING_ACK",
                        "batch_id": manifest["batch_id"],
                        "manifest": str(manifest_path),
                        "action": "rerun_with_upload_to_resume_exact_batch",
                    },
                    indent=2,
                )
            )
            return 0
        ack = finish_pending(manifest_path, manifest, args.cutoffs, args.ack_state, args.receiver)
        print(
            json.dumps(
                {
                    "status": "IMPORTED",
                    "batch_id": manifest["batch_id"],
                    "ack": ack,
                    "source_rows_deleted": 0,
                    "recovery": "EXACT_BATCH_RESUMED",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    cutoffs = load_cutoffs(args.cutoffs)
    batch_id = (
        "nobitex-margin6-"
        + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        + "-"
        + uuid.uuid4().hex[:8]
    )
    snapshot = args.out / (batch_id + ".sqlite3")
    result = export_snapshot(
        args.source, cutoffs, snapshot, args.ack_state, args.max_events_per_series
    )
    if result is None:
        print(
            json.dumps(
                {
                    "status": "NO_NEW_EVENTS",
                    "source_rows_deleted": 0,
                    "source_database_modified": False,
                },
                indent=2,
            )
        )
        return 0
    if int(result["byte_count"]) > args.max_snapshot_bytes:
        snapshot.unlink(missing_ok=True)
        raise RuntimeError("snapshot_exceeds_receiver_safe_limit; split_required")

    manifest = {
        "protocol": "atlas.transfer.source-retained.v1",
        "batch_id": batch_id,
        "source_node": "webdade-sahand",
        "scope": {
            "venue": "nobitex",
            "market_type": "MARGIN",
            "symbols": list(SYMBOLS),
            "kinds": list(KINDS),
        },
        "cutoffs_exclusive": cutoffs,
        **result,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "source_rows_deleted": 0,
        "source_database_modified": False,
        "status": "SNAPSHOT_READY",
    }
    manifest_path = args.out / (batch_id + ".manifest.json")
    atomic_json(manifest_path, manifest)
    print(json.dumps({"manifest": str(manifest_path), **manifest}, ensure_ascii=False, indent=2))
    if args.upload:
        ack = finish_pending(manifest_path, manifest, args.cutoffs, args.ack_state, args.receiver)
        print(
            json.dumps(
                {
                    "status": "IMPORTED",
                    "batch_id": batch_id,
                    "ack": ack,
                    "source_rows_deleted": 0,
                    "cutoffs_advanced": len(result["max_received_at_by_symbol_kind"]),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print("DRY_RUN_ONLY: no upload, no destination writes, no source changes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
