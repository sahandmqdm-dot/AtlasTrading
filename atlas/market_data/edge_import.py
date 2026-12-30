"""Read-only validation and transactional import of VPS Edge SQLite snapshots."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.market_data.database import AtlasMarketDataDatabase

REQUIRED_COLUMNS = {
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
}


class EdgeImportError(ValueError):
    """Raised when an Edge snapshot fails integrity, identity, or schema checks."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def import_edge_sqlite_batch(
    source_path: str | Path,
    *,
    batch_id: str,
    source_node: str,
    expected_sha256: str,
    expected_byte_count: int,
    store: AtlasMarketDataDatabase,
) -> dict[str, Any]:
    """Validate a SQLite snapshot, stream its events, and commit one atomic import."""
    path = Path(source_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    actual_bytes = path.stat().st_size
    if actual_bytes != expected_byte_count:
        raise EdgeImportError("byte_count_mismatch")
    actual_sha = _sha256(path)
    if actual_sha.lower() != expected_sha256.lower():
        raise EdgeImportError("sha256_mismatch")

    uri = path.resolve().as_uri() + "?mode=ro"
    source = sqlite3.connect(uri, uri=True, timeout=30)
    source.row_factory = sqlite3.Row
    try:
        integrity = source.execute("PRAGMA quick_check").fetchone()[0]
        if integrity != "ok":
            raise EdgeImportError("source_sqlite_integrity_failed")
        tables = {
            row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "market_events" not in tables:
            raise EdgeImportError("market_events_table_missing")
        columns = {row[1] for row in source.execute("PRAGMA table_info(market_events)")}
        missing = REQUIRED_COLUMNS - columns
        if missing:
            raise EdgeImportError("market_events_columns_missing:" + ",".join(sorted(missing)))
        has_raw_payload_hash = "raw_payload_hash" in columns
        raw_hash_select = "raw_payload_hash" if has_raw_payload_hash else "NULL AS raw_payload_hash"
        event_count = source.execute("SELECT COUNT(*) FROM market_events").fetchone()[0]
        manifest = {
            "batch_id": batch_id,
            "source_node": source_node,
            "sha256": actual_sha,
            "byte_count": actual_bytes,
            "event_count": event_count,
            "source_schema": "atlas_edge.market_events.v1",
            "source_tables": sorted(tables),
            "raw_payload_hash_column_present": has_raw_payload_hash,
        }
        store.begin_batch(batch_id, source_node, actual_sha, actual_bytes, event_count, manifest)

        def events() -> Iterator[dict[str, Any]]:
            cursor = source.execute(
                f"""SELECT event_id,venue,symbol,market_type,kind,exchange_ts_ms,
                   received_at,available_at,observed_at,source,payload_json,
                   schema_version,sequence,snapshot_id,is_backfill,{raw_hash_select}
                   FROM market_events ORDER BY event_id"""
            )
            for row in cursor:
                try:
                    payload = json.loads(row["payload_json"])
                except (TypeError, json.JSONDecodeError) as exc:
                    raise EdgeImportError("invalid_event_payload_json") from exc
                if not isinstance(payload, dict):
                    raise EdgeImportError("event_payload_must_be_object")
                yield {
                    "event_id": row["event_id"],
                    "venue": row["venue"],
                    "symbol": row["symbol"],
                    "market_type": row["market_type"],
                    "kind": row["kind"],
                    "exchange_ts_ms": row["exchange_ts_ms"],
                    "received_at": row["received_at"],
                    "available_at": row["available_at"],
                    "observed_at": row["observed_at"],
                    "source": row["source"],
                    "payload": payload,
                    "schema_version": row["schema_version"],
                    "sequence": row["sequence"],
                    "snapshot_id": row["snapshot_id"],
                    "is_backfill": bool(row["is_backfill"]),
                    "raw_payload_hash": row["raw_payload_hash"],
                }

        receipt = store.import_event_stream(
            batch_id, events(), event_count, actual_sha, actual_bytes
        )
        return {
            **receipt,
            "source_node": source_node,
            "source_path": str(path),
            "source_integrity": integrity,
        }
    finally:
        source.close()


def _catalog_readback_hash(rows) -> str:
    digest = hashlib.sha256()
    for row in rows:
        for value in row:
            digest.update(str(value if value is not None else "").encode("utf-8"))
            digest.update(bytes((0,)))
        digest.update(bytes((10,)))
    return digest.hexdigest()


def import_instrument_catalog_batch(
    source_path: str | Path,
    *,
    batch_id: str,
    source_node: str,
    expected_sha256: str,
    expected_byte_count: int,
    store: AtlasMarketDataDatabase,
) -> dict[str, Any]:
    """Validate and atomically import successful public instrument snapshots."""
    path = Path(source_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    actual_bytes = path.stat().st_size
    if actual_bytes != expected_byte_count:
        raise EdgeImportError("byte_count_mismatch")
    actual_sha = _sha256(path)
    if actual_sha.lower() != expected_sha256.lower():
        raise EdgeImportError("sha256_mismatch")

    uri = path.resolve().as_uri() + "?mode=ro"
    source = sqlite3.connect(uri, uri=True, timeout=30)
    source.row_factory = sqlite3.Row
    try:
        integrity = source.execute("PRAGMA quick_check").fetchone()[0]
        if integrity != "ok":
            raise EdgeImportError("source_sqlite_integrity_failed")
        tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"instruments", "fetch_runs"}.issubset(tables):
            raise EdgeImportError("instrument_inventory_tables_missing")
        required_instruments = {
            "exchange",
            "symbol",
            "base",
            "quote",
            "settle",
            "contract_type",
            "status",
            "raw_json",
            "last_seen",
            "active",
        }
        required_runs = {
            "run_id",
            "exchange",
            "started_at",
            "finished_at",
            "ok",
            "instrument_count",
            "error",
        }
        instrument_columns = {r[1] for r in source.execute("PRAGMA table_info(instruments)")}
        run_columns = {r[1] for r in source.execute("PRAGMA table_info(fetch_runs)")}
        if required_instruments - instrument_columns:
            raise EdgeImportError("instrument_inventory_columns_missing")
        if required_runs - run_columns:
            raise EdgeImportError("fetch_runs_columns_missing")

        latest = {}
        for run in source.execute(
            """SELECT run_id,exchange,started_at,finished_at,instrument_count
               FROM fetch_runs WHERE ok=1
               ORDER BY COALESCE(finished_at,started_at),run_id"""
        ):
            latest[run["exchange"]] = dict(run)
        if not latest:
            raise EdgeImportError("no_successful_instrument_fetch_runs")

        records = []
        venue_market_types = set()
        venue_counts = {}
        for venue, run in latest.items():
            rows = source.execute(
                """SELECT exchange,symbol,base,quote,settle,contract_type,status,
                          raw_json,last_seen
                   FROM instruments WHERE exchange=? AND active=1 ORDER BY symbol""",
                (venue,),
            ).fetchall()
            if not rows or len(rows) != int(run["instrument_count"]):
                raise EdgeImportError(
                    f"instrument_count_mismatch:{venue}:run={run['instrument_count']}:rows={len(rows)}"
                )
            venue_counts[venue] = len(rows)
            for row in rows:
                contract_type = str(row["contract_type"] or "").upper()
                if "PERPETUAL" in contract_type or contract_type in {"SWAP", "LINEAR"}:
                    market_type = "PERPETUAL"
                elif contract_type == "SPOT":
                    market_type = "SPOT"
                elif contract_type == "MARGIN":
                    market_type = "MARGIN"
                else:
                    market_type = "UNKNOWN"
                venue_market_types.add((venue, market_type))
                raw_json = row["raw_json"] or "{}"
                if not isinstance(raw_json, str):
                    raw_json = json.dumps(raw_json, sort_keys=True, separators=(",", ":"))
                records.append(
                    (
                        venue,
                        row["symbol"],
                        row["symbol"],
                        market_type,
                        row["base"],
                        row["quote"],
                        row["settle"],
                        "TRADING"
                        if str(row["status"]).strip().lower()
                        in {"trading", "open", "active", "normal", "0", "live"}
                        else "CLOSED",
                        raw_json,
                        row["last_seen"] or run["finished_at"],
                    )
                )

        records.sort(key=lambda x: (x[0], x[1], x[3]))
        instrument_count = len(records)
        manifest = {
            "batch_id": batch_id,
            "source_node": source_node,
            "sha256": actual_sha,
            "byte_count": actual_bytes,
            "instrument_count": instrument_count,
            "venue_counts": venue_counts,
            "source_schema": "atlas_edge.instruments.v1",
            "successful_fetch_runs": {venue: run["run_id"] for venue, run in latest.items()},
        }
        received_at = datetime.now(UTC).isoformat()
        db = store.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                """SELECT sha256,byte_count,instrument_count,status,manifest_json
                   FROM catalog_import_batches WHERE batch_id=?""",
                (batch_id,),
            ).fetchone()
            identity = (actual_sha, actual_bytes, instrument_count)
            if old is not None:
                if tuple(old[:3]) != identity:
                    raise EdgeImportError("catalog_batch_id_conflict")
                if old["status"] == "IMPORTED":
                    receipt = db.execute(
                        "SELECT * FROM catalog_transfer_receipts WHERE batch_id=?",
                        (batch_id,),
                    ).fetchone()
                    if receipt is None:
                        raise EdgeImportError("catalog_import_receipt_missing")
                    try:
                        stored_manifest = json.loads(old["manifest_json"] or "{}")
                    except (TypeError, json.JSONDecodeError) as exc:
                        raise EdgeImportError("catalog_import_manifest_invalid") from exc
                    venue_counts = stored_manifest.get("venue_counts")
                    if not isinstance(venue_counts, dict):
                        raise EdgeImportError("catalog_import_venue_counts_missing")
                    db.rollback()
                    result = dict(receipt)
                    result["status"] = "IMPORTED"
                    result["venue_counts"] = venue_counts
                    return result
            else:
                db.execute(
                    """INSERT INTO catalog_import_batches(
                       batch_id,source_node,sha256,byte_count,instrument_count,status,
                       received_at,manifest_json)
                       VALUES(?,?,?,?,?,'VALIDATED',?,?)""",
                    (
                        batch_id,
                        source_node,
                        actual_sha,
                        actual_bytes,
                        instrument_count,
                        received_at,
                        _json_catalog(manifest),
                    ),
                )

            # Merge-only snapshot: do not mark unrelated existing instruments NOT_SEEN.
            # This receiver may ingest a scoped symbol universe (e.g. Margin core six),
            # not a complete exchange-wide inventory.
            for row in records:
                db.execute(
                    """INSERT INTO instrument_catalog(
                       venue,instrument_id,symbol,market_type,base_asset,quote_asset,
                       settle_asset,status,raw_json,observed_at,received_at,source_batch_id)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(venue,instrument_id,market_type) DO UPDATE SET
                       symbol=excluded.symbol,base_asset=excluded.base_asset,
                       quote_asset=excluded.quote_asset,settle_asset=excluded.settle_asset,
                       status=excluded.status,raw_json=excluded.raw_json,
                       observed_at=excluded.observed_at,received_at=excluded.received_at,
                       source_batch_id=excluded.source_batch_id""",
                    (*row, received_at, batch_id),
                )
            readback_rows = db.execute(
                """SELECT venue,instrument_id,symbol,market_type,base_asset,quote_asset,
                          settle_asset,status,raw_json,observed_at
                   FROM instrument_catalog WHERE source_batch_id=? AND status='TRADING'
                   ORDER BY venue,instrument_id,market_type""",
                (batch_id,),
            ).fetchall()
            readback = [tuple(r) for r in readback_rows]
            if len(readback) != instrument_count:
                raise EdgeImportError("catalog_readback_count_mismatch")
            readback_hash = _catalog_readback_hash(readback)
            expected_hash = _catalog_readback_hash(records)
            if readback_hash != expected_hash:
                raise EdgeImportError("catalog_readback_hash_mismatch")
            imported_at = datetime.now(UTC).isoformat()
            db.execute(
                "UPDATE catalog_import_batches SET status='IMPORTED',imported_at=? WHERE batch_id=?",
                (imported_at, batch_id),
            )
            db.execute(
                """INSERT OR REPLACE INTO catalog_transfer_receipts(
                   batch_id,sha256,byte_count,imported_instrument_count,readback_hash,acknowledged_at)
                   VALUES(?,?,?,?,?,?)""",
                (batch_id, actual_sha, actual_bytes, instrument_count, readback_hash, imported_at),
            )
            db.commit()
            return {
                "batch_id": batch_id,
                "sha256": actual_sha,
                "byte_count": actual_bytes,
                "imported_instrument_count": instrument_count,
                "readback_hash": readback_hash,
                "status": "IMPORTED",
                "acknowledged_at": imported_at,
                "venue_counts": venue_counts,
            }
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    finally:
        source.close()


def _json_catalog(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
