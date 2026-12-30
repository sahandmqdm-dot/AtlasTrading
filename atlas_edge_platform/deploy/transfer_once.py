#!/usr/bin/env python3
"""One-use, target-scoped VPS -> Windows transfer. No continuous worker loop."""
from __future__ import annotations
import argparse, hashlib, json, os, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("/home/atlasops/futures-collector/atlas_edge_platform")
sys.path.insert(0, str(ROOT))
from atlas_edge.transfer import TransferManager, TransferError
from atlas_edge.domain import utc_now

DB = ROOT / "state/edge_events.sqlite3"
SPOOL = ROOT / "spool/pending"
APPROVAL = ROOT / "state/transfer_approval.json"
SNAPSHOT_IDS = ROOT / "state/atlas_next_snapshot_ids.json"
DUPLICATE_AUDIT = ROOT / "state/atlas_next_snapshot_duplicate_audit.json"
AUDIT = ROOT / "logs/transfer_approval_audit.jsonl"
RECEIVER = "http://100.75.247.95:8790/v2/events"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "ZECUSDT", "SOLUSDT", "XRPUSDT", "NEARUSDT")
FUTURES_VENUES = ("bitget", "bybit", "gate")
FUTURES_KINDS = ("CANDLE", "ORDERBOOK", "TICKER", "TRADE_AGGREGATE")
MARGIN_KINDS = ("ORDERBOOK", "TRADE")

def log(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False, sort_keys=True), flush=True)

def parse_ts(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TransferError("timestamp_timezone_missing")
    return parsed



def load_verified_duplicate_audit():
    if not SNAPSHOT_IDS.is_file() or not DUPLICATE_AUDIT.is_file():
        raise TransferError("verified_duplicate_audit_missing")
    audit = json.loads(DUPLICATE_AUDIT.read_text(encoding="utf-8"))
    if audit.get("status") != "VERIFIED" or audit.get("scope") != "atlas_current_snapshot_windows_duplicate_intersection_v1":
        raise TransferError("duplicate_audit_not_verified")
    if audit.get("source_quick_check") != "ok" or audit.get("windows_quick_check") != "ok":
        raise TransferError("duplicate_audit_integrity_not_ok")
    raw = SNAPSHOT_IDS.read_bytes()
    if hashlib.sha256(raw).hexdigest() != audit.get("snapshot_ids_file_sha256"):
        raise TransferError("duplicate_audit_snapshot_hash_mismatch")
    snapshot = json.loads(raw)
    if snapshot.get("cutoff_utc") != audit.get("snapshot_cutoff_utc") or snapshot.get("event_count") != audit.get("snapshot_event_count"):
        raise TransferError("duplicate_audit_snapshot_identity_mismatch")
    snapshot_ids = snapshot.get("event_ids")
    if not isinstance(snapshot_ids, list) or len(snapshot_ids) != len(set(snapshot_ids)) or len(snapshot_ids) != int(audit.get("snapshot_unique_id_count", -1)):
        raise TransferError("duplicate_audit_snapshot_ids_invalid")
    ids = audit.get("matched_event_ids")
    if not isinstance(ids, list) or len(ids) != int(audit.get("matched_count", -1)) or len(ids) != len(set(ids)):
        raise TransferError("duplicate_audit_matched_ids_invalid")
    if not set(ids).issubset(set(snapshot_ids)):
        raise TransferError("duplicate_audit_ids_outside_snapshot")
    if audit.get("semantic_payload_hash_matches") != len(ids) or audit.get("semantic_payload_hash_mismatches") != 0:
        raise TransferError("duplicate_audit_semantic_hash_not_verified")
    if audit.get("raw_payload_hash_mismatches") != len(ids):
        raise TransferError("duplicate_audit_raw_payload_mismatch_unexpected")
    return audit, set(ids), set(snapshot_ids)


def exclude_verified_existing_duplicates(rows, audit, duplicate_ids, snapshot_ids):
    if any(row["event_id"] not in snapshot_ids for row in rows):
        raise TransferError("selected_event_not_in_verified_snapshot")
    excluded = [row for row in rows if row["event_id"] in duplicate_ids]
    if len(rows) != int(audit.get("target_scope_selected_before_exclusion", -1)):
        raise TransferError("duplicate_audit_selection_count_mismatch")
    if len(excluded) != int(audit.get("target_scope_duplicate_overlap_count", -1)):
        raise TransferError("duplicate_audit_overlap_count_mismatch")
    filtered = [row for row in rows if row["event_id"] not in duplicate_ids]
    if len(filtered) != int(audit.get("target_scope_missing_count", -1)):
        raise TransferError("duplicate_audit_missing_count_mismatch")
    if any((row["venue"], row["market_type"], row["kind"]) != ("nobitex", "MARGIN", "TRADE") for row in excluded):
        raise TransferError("duplicate_audit_unexpected_overlap_kind")
    selected_instrument_symbols = {row["symbol"] for row in rows if row["venue"] == "nobitex" and row["market_type"] == "MARGIN" and row["kind"] == "INSTRUMENT"}
    filtered_instrument_symbols = {row["symbol"] for row in filtered if row["venue"] == "nobitex" and row["market_type"] == "MARGIN" and row["kind"] == "INSTRUMENT"}
    if filtered_instrument_symbols != selected_instrument_symbols:
        raise TransferError("duplicate_filter_removed_required_instrument_snapshot")
    return filtered, sorted(row["event_id"] for row in excluded)


def select_rows(conn, cutoff):
    sql = """
    WITH active_symbols(symbol) AS (
      VALUES (?), (?), (?), (?), (?), (?)
    ),
    base AS (
      SELECT event_id, venue, market_type,
        UPPER(REPLACE(REPLACE(symbol,'_',''),'-','')) AS canonical_symbol,
        kind, received_at
      FROM market_events
      WHERE received_at<=? AND COALESCE(is_backfill,0)=0
        AND observed_at IS NOT NULL AND observed_at<>''
        AND available_at IS NOT NULL AND available_at<>''
        AND received_at IS NOT NULL AND received_at<>''
        AND source IS NOT NULL AND source<>''
        AND exchange_ts_ms IS NOT NULL
        AND (
          (venue IN ('bitget','bybit','gate') AND market_type='PERPETUAL'
            AND UPPER(REPLACE(REPLACE(symbol,'_',''),'-','')) IN
              (SELECT symbol FROM active_symbols)
            AND kind IN ('CANDLE','ORDERBOOK','TICKER','TRADE_AGGREGATE'))
          OR
          (venue='nobitex' AND market_type='MARGIN'
            AND symbol IN (SELECT symbol FROM active_symbols)
            AND kind IN ('ORDERBOOK','TRADE'))
        )
    ),
    ranked_history AS (
      SELECT event_id, venue, market_type, canonical_symbol, kind,
        ROW_NUMBER() OVER (
          PARTITION BY venue,market_type,canonical_symbol,kind
          ORDER BY received_at ASC,event_id ASC
        ) AS rn
      FROM base
    ),
    latest_snapshots AS (
      SELECT event_id FROM (
        SELECT event_id,
          ROW_NUMBER() OVER (
            PARTITION BY venue,market_type,canonical_symbol,kind
            ORDER BY received_at DESC,event_id DESC
          ) AS rn
        FROM base
        WHERE kind IN ('ORDERBOOK','TICKER')
      ) WHERE rn=1
    ),
    latest_instruments AS (
      SELECT event_id FROM (
        SELECT e.event_id,
          ROW_NUMBER() OVER (
            PARTITION BY e.symbol ORDER BY e.received_at DESC,e.event_id DESC
          ) AS rn
        FROM market_events e
        WHERE e.received_at<=? AND e.venue='nobitex' AND e.market_type='MARGIN'
          AND e.kind='INSTRUMENT' AND e.symbol IN (SELECT symbol FROM active_symbols)
          AND COALESCE(e.is_backfill,0)=0
          AND e.observed_at IS NOT NULL AND e.observed_at<>''
          AND e.available_at IS NOT NULL AND e.available_at<>''
          AND e.received_at IS NOT NULL AND e.received_at<>''
          AND e.source IS NOT NULL AND e.source<>''
          AND e.exchange_ts_ms IS NOT NULL
      ) WHERE rn<=100
    ),
    historical_selection AS (
      SELECT event_id FROM ranked_history
      WHERE
        (venue IN ('bitget','bybit','gate') AND kind='CANDLE' AND rn<=300)
        OR (venue IN ('bitget','bybit','gate') AND kind='ORDERBOOK' AND rn<=200)
        OR (venue IN ('bitget','bybit','gate') AND kind='TICKER' AND rn<=200)
        OR (venue IN ('bitget','bybit','gate') AND kind='TRADE_AGGREGATE' AND rn<=2000)
        OR (venue='nobitex' AND kind='ORDERBOOK' AND rn<=500)
        OR (venue='nobitex' AND kind='TRADE' AND rn<=500)
    ),
    selected AS (
      SELECT event_id FROM latest_instruments
      UNION SELECT event_id FROM latest_snapshots
      UNION SELECT event_id FROM historical_selection
    )
    SELECT e.* FROM market_events e
    WHERE e.event_id IN (SELECT event_id FROM selected)
    ORDER BY e.received_at ASC,e.event_id ASC
    """
    rows = conn.execute(sql, (*SYMBOLS, cutoff, cutoff)).fetchall()
    if not rows:
        raise TransferError("no_target_scope_events")
    ids = [r["event_id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise TransferError("duplicate_event_ids_in_selection")
    instruments = {r["symbol"] for r in rows
        if r["venue"] == "nobitex" and r["market_type"] == "MARGIN" and r["kind"] == "INSTRUMENT"}
    available_instruments = {r[0] for r in conn.execute(
        """SELECT DISTINCT symbol FROM market_events
           WHERE received_at<=? AND venue='nobitex' AND market_type='MARGIN'
             AND kind='INSTRUMENT' AND symbol IN (?, ?, ?, ?, ?, ?)
             AND COALESCE(is_backfill,0)=0
             AND observed_at IS NOT NULL AND observed_at<>''
             AND available_at IS NOT NULL AND available_at<>''
             AND received_at IS NOT NULL AND received_at<>''
             AND source IS NOT NULL AND source<>'' AND exchange_ts_ms IS NOT NULL""",
        (cutoff, *SYMBOLS),
    )}
    missing = sorted(available_instruments - instruments)
    if missing:
        raise TransferError("nobitex_margin_instrument_snapshot_missing:" + ",".join(missing))
    for row in rows:
        if int(row["is_backfill"] or 0) != 0:
            raise TransferError("backfill_in_transfer_selection")
        if row["venue"] not in (*FUTURES_VENUES, "nobitex"):
            raise TransferError("venue_out_of_scope:" + str(row["venue"]))
        if row["venue"] == "nobitex":
            if row["market_type"] != "MARGIN" or row["symbol"] not in SYMBOLS:
                raise TransferError("nobitex_market_out_of_scope")
            if row["kind"] not in (*MARGIN_KINDS, "INSTRUMENT"):
                raise TransferError("nobitex_kind_out_of_scope")
        else:
            if row["market_type"] != "PERPETUAL" or row["symbol"].replace("_", "") not in SYMBOLS:
                raise TransferError("futures_symbol_or_market_out_of_scope")
            if row["kind"] not in FUTURES_KINDS:
                raise TransferError("futures_kind_out_of_scope")
        for field in ("received_at", "available_at", "observed_at"):
            if not row[field]:
                raise TransferError("missing_" + field)
        if "exchange_ts_ms" in row.keys() and row["exchange_ts_ms"] is None:
            raise TransferError("missing_exchange_timestamp")
        if row["kind"] == "ORDERBOOK" and not row["snapshot_id"]:
            raise TransferError("orderbook_snapshot_id_missing")
        observed = parse_ts(row["observed_at"])
        available = parse_ts(row["available_at"])
        received = parse_ts(row["received_at"])
        if not (observed <= available <= received):
            raise TransferError("pit_timestamp_order_violation")
        if not row["source"]:
            raise TransferError("source_lineage_missing")
        json.loads(row["payload_json"])
    return rows

def create_filtered_batch(manager, batch_id, rows, columns, create_sql, snapshot_cutoff, excluded_duplicate_ids):
    target = SPOOL / (batch_id + ".sqlite3")
    manifest = SPOOL / (batch_id + ".manifest.json")
    tmp = SPOOL / (batch_id + ".tmp.sqlite3")
    if target.exists() or manifest.exists() or tmp.exists():
        raise FileExistsError(batch_id)
    try:
        dst = sqlite3.connect(tmp)
        try:
            dst.execute(create_sql)
            col_sql = ",".join('"' + c.replace('"', '""') + '"' for c in columns)
            placeholders = ",".join("?" for _ in columns)
            dst.executemany(
                f"INSERT INTO market_events({col_sql}) VALUES({placeholders})",
                [tuple(r) for r in rows],
            )
            dst.commit()
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise TransferError("snapshot_integrity_failed")
        finally:
            dst.close()
        os.replace(tmp, target)
        ids = [r["event_id"] for r in rows]
        meta = {
            "batch_id": batch_id, "sha256": manager.sha(target),
            "byte_count": target.stat().st_size, "event_count": len(ids),
            "event_ids": ids, "expected_readback_hash": manager._expected_readback_hash(target),
            "created_at": utc_now(), "path": str(target), "status": "PENDING_ACK",
            "selection_scope": "atlas_target_scope_v1",
            "selection_policy": "stratified_oldest_history_plus_latest_snapshots_cutoff_deduplicated_v4_bulk",
            "snapshot_cutoff_utc": snapshot_cutoff,
            "excluded_existing_duplicate_count": len(excluded_duplicate_ids),
            "excluded_existing_duplicate_event_ids": sorted(excluded_duplicate_ids),
            "venues": list(FUTURES_VENUES) + ["nobitex"],
            "symbols": list(SYMBOLS),
        }
        manager._atomic_json(manifest, meta)
        return meta
    except Exception:
        tmp.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        manifest.unlink(missing_ok=True)
        raise

def consume_approval():
    if not APPROVAL.exists():
        raise TransferError("no_one_use_approval")
    record = json.loads(APPROVAL.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    expiry = datetime.fromisoformat(record["expires_at"].replace("Z", "+00:00"))
    if (record.get("approved") is not True or record.get("scope") != "vps_to_windows"
        or record.get("approved_date_utc") != now.date().isoformat()
        or expiry.tzinfo is None or expiry <= now):
        raise TransferError("approval_invalid_or_expired")
    consumed = ROOT / "state" / ("transfer_approval.consumed." + now.strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    os.replace(APPROVAL, consumed)
    event = {
        "approved": False, "scope": "vps_to_windows",
        "consumed_at_utc": now.isoformat(), "reason": "one_use_approval_consumed",
        "approval": record,
    }
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return event

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    SPOOL.mkdir(parents=True, exist_ok=True)
    audit, duplicate_ids, snapshot_ids = load_verified_duplicate_audit()
    if args.dry_run:
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            selected = select_rows(conn, audit["snapshot_cutoff_utc"])
            rows, excluded_ids = exclude_verified_existing_duplicates(selected, audit, duplicate_ids, snapshot_ids)
            summary = {}
            for r in rows:
                key = (r["venue"], r["market_type"], r["kind"])
                summary["/".join(key)] = summary.get("/".join(key), 0) + 1
            if not rows:
                log("dry_run_selection", count=0, selected_before_exclusion=len(selected),
                    excluded_existing_duplicate_count=len(excluded_ids),
                    excluded_existing_duplicate_event_ids=excluded_ids,
                    snapshot_cutoff_utc=audit["snapshot_cutoff_utc"], summary={}, symbols=[],
                    oldest_received_at=None, latest_received_at=None,
                    status="SNAPSHOT_TARGET_SCOPE_EXHAUSTED")
            else:
                log("dry_run_selection", count=len(rows), selected_before_exclusion=len(selected),
                    excluded_existing_duplicate_count=len(excluded_ids),
                    excluded_existing_duplicate_event_ids=excluded_ids,
                    snapshot_cutoff_utc=audit["snapshot_cutoff_utc"], summary=summary,
                    symbols=sorted({r["symbol"] for r in rows}),
                    oldest_received_at=min(r["received_at"] for r in rows),
                    latest_received_at=max(r["received_at"] for r in rows))
        finally:
            conn.close()
        return 0

    # Cron may call this every five minutes; absence of a token is a normal no-op.
    if not APPROVAL.exists():
        log("transfer_blocked", reason="no_one_use_approval")
        return 0
    # Consume the approval before any network transfer. One invocation can upload one batch only.
    consumed = consume_approval()
    log("approval_consumed", consumed_at_utc=consumed["consumed_at_utc"])
    pending = list(SPOOL.glob("*.manifest.json"))
    if len(pending) > 1:
        raise TransferError("multiple_pending_batches_fail_closed")
    manager = TransferManager(DB, SPOOL)
    if pending:
        meta = json.loads(pending[0].read_text(encoding="utf-8"))
        if meta.get("selection_scope") != "atlas_target_scope_v1":
            raise TransferError("pending_batch_scope_not_approved")
        batch_id = meta["batch_id"]
        log("resuming_scoped_pending_batch", batch_id=batch_id, event_count=meta.get("event_count"))
    else:
        conn = sqlite3.connect(DB, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise TransferError("source_integrity_failed")
            columns = [r[1] for r in conn.execute("PRAGMA table_info(market_events)")]
            create_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='market_events'"
            ).fetchone()[0]
            selected = select_rows(conn, audit["snapshot_cutoff_utc"])
            rows, excluded_ids = exclude_verified_existing_duplicates(selected, audit, duplicate_ids, snapshot_ids)
            if not rows:
                log("snapshot_target_scope_exhausted", selected_before_exclusion=len(selected),
                    excluded_existing_duplicate_count=len(excluded_ids),
                    snapshot_cutoff_utc=audit["snapshot_cutoff_utc"])
                return 0
        finally:
            conn.close()
        batch_id = "atlas-target-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        meta = create_filtered_batch(manager, batch_id, rows, columns, create_sql,
                                     audit["snapshot_cutoff_utc"], excluded_ids)
        log("filtered_batch_created", batch_id=batch_id, event_count=meta["event_count"],
            byte_count=meta["byte_count"], symbols=meta["symbols"],
            snapshot_cutoff_utc=meta["snapshot_cutoff_utc"],
            excluded_existing_duplicate_count=meta["excluded_existing_duplicate_count"])
    result = manager.upload_batch(batch_id, RECEIVER)
    ack_path = SPOOL / "completed" / (batch_id + ".ack.json")
    ack = json.loads(ack_path.read_text(encoding="utf-8"))
    if (ack.get("status") != "IMPORTED" or ack.get("imported_event_count") != meta["event_count"]
        or ack.get("readback_hash") != meta["expected_readback_hash"]):
        raise TransferError("post_upload_ack_verification_failed")
    log("one_batch_transfer_complete", batch_id=batch_id, status=result["status"],
        imported_event_count=ack["imported_event_count"],
        excluded_existing_duplicate_count=meta.get("excluded_existing_duplicate_count", 0),
        snapshot_cutoff_utc=meta.get("snapshot_cutoff_utc"),
        readback_hash_match=True, acknowledged_at=ack.get("acknowledged_at"))
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log("one_batch_transfer_failed", error=type(exc).__name__, message=str(exc))
        raise