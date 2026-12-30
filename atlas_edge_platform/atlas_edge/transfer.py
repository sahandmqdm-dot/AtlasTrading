"""Durable VPS snapshot transfer, exact ACK validation and safe spool cleanup."""
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

from .domain import utc_now


class TransferError(RuntimeError):
    pass


class TransferManager:
    def __init__(self, source_db, spool_dir):
        self.source_db = Path(source_db)
        self.spool_dir = Path(spool_dir)
        self.completed_dir = self.spool_dir / "completed"
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        self.completed_dir.mkdir(parents=True, exist_ok=True)
        self.recover_acknowledged_purges()

    @staticmethod
    def sha(path):
        digest = hashlib.sha256()
        with Path(path).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _expected_readback_hash(snapshot_path):
        digest = hashlib.sha256()
        uri = f"file:{Path(snapshot_path).resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            if "market_events" not in tables:
                return digest.hexdigest()
            columns = {r[1] for r in conn.execute("PRAGMA table_info(market_events)")}
            if not {"event_id", "payload_json"}.issubset(columns):
                raise TransferError("market_events_schema_not_importable")
            for event_id, payload_json in conn.execute(
                "SELECT event_id,payload_json FROM market_events ORDER BY event_id"
            ):
                payload = json.loads(payload_json)
                canonical = json.dumps(
                    payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
                digest.update(event_id.encode())
                digest.update(bytes((0,)))
                digest.update(canonical.encode())
                digest.update(bytes((10,)))
            return digest.hexdigest()
        finally:
            conn.close()

    @staticmethod
    def _fsync_dir(path):
        if os.name == "nt":
            return
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def _atomic_json(path, payload):
        path = Path(path)
        fd, tmp = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, sort_keys=True, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
            TransferManager._fsync_dir(path.parent)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _validate_ack(self, batch_id, meta, ack):
        expected = {
            "batch_id": batch_id,
            "sha256": meta["sha256"],
            "byte_count": meta["byte_count"],
            "imported_event_count": meta["event_count"],
            "status": "IMPORTED",
        }
        if not isinstance(ack, dict) or any(
            ack.get(key) != value for key, value in expected.items()
        ):
            raise TransferError("ack_mismatch_pending_preserved")
        readback_hash = ack.get("readback_hash")
        if not isinstance(readback_hash, str) or not re.fullmatch(
            r"[a-fA-F0-9]{64}", readback_hash
        ):
            raise TransferError("ack_readback_hash_missing_pending_preserved")
        if readback_hash.lower() != meta.get("expected_readback_hash", "").lower():
            raise TransferError("ack_readback_hash_mismatch_pending_preserved")
        acknowledged_at = ack.get("acknowledged_at")
        try:
            parsed = datetime.fromisoformat(acknowledged_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("timezone required")
        except (AttributeError, TypeError, ValueError) as exc:
            raise TransferError("ack_timestamp_invalid_pending_preserved") from exc

    def create_batch(self, batch_id, max_events=5000, received_before=None, selection_scope=None):
        if not batch_id or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", batch_id):
            raise ValueError("invalid_batch_id")
        if isinstance(max_events, bool) or int(max_events) < 1 or int(max_events) > 100000:
            raise ValueError("invalid_max_events")
        if not self.source_db.exists():
            raise FileNotFoundError(self.source_db)
        self.recover_acknowledged_purges()
        target = self.spool_dir / (batch_id + ".sqlite3")
        manifest_path = self.spool_dir / (batch_id + ".manifest.json")
        if target.exists() or manifest_path.exists():
            raise FileExistsError(target)
        pending = list(self.spool_dir.glob("*.manifest.json"))
        if pending:
            raise TransferError("pending_batch_must_be_acknowledged_before_new_batch")
        source_uri = self.source_db.resolve().as_uri() + "?mode=ro"
        src = sqlite3.connect(source_uri, uri=True, timeout=30)
        src.execute("PRAGMA query_only=ON")
        src.row_factory = sqlite3.Row
        fd, tmp_name = tempfile.mkstemp(prefix=batch_id + ".", suffix=".sqlite3.tmp", dir=self.spool_dir)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "market_events" not in tables:
                raise TransferError("market_events_table_missing")
            columns = [r[1] for r in src.execute("PRAGMA table_info(market_events)")]
            if not {"event_id", "payload_json"}.issubset(columns):
                raise TransferError("market_events_schema_not_importable")
            snapshot_cutoff = None
            if received_before is not None:
                parsed_cutoff = datetime.fromisoformat(str(received_before).replace("Z", "+00:00"))
                if parsed_cutoff.tzinfo is None or parsed_cutoff.utcoffset() is None:
                    raise ValueError("received_before_requires_timezone")
                if "received_at" not in columns:
                    raise TransferError("received_at_column_required_for_snapshot")
                snapshot_cutoff = str(received_before)
                rows = src.execute(
                    "SELECT * FROM market_events INDEXED BY ix_events_received "
                    "WHERE received_at<=? ORDER BY received_at LIMIT ?",
                    (snapshot_cutoff, int(max_events)),
                ).fetchall()
            else:
                order_by = "received_at,event_id" if "received_at" in columns else "event_id"
                rows = src.execute(
                    f"SELECT * FROM market_events ORDER BY {order_by} LIMIT ?", (int(max_events),)
                ).fetchall()
            if not rows:
                raise TransferError("no_untransferred_events")
            create_sql = src.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='market_events'"
            ).fetchone()[0]
            dst = sqlite3.connect(tmp, timeout=30)
            try:
                dst.execute(create_sql)
                placeholders = ",".join("?" for _ in columns)
                col_sql = ",".join('"' + name.replace('"', '""') + '"' for name in columns)
                dst.executemany(
                    f"INSERT INTO market_events({col_sql}) VALUES({placeholders})",
                    [tuple(row) for row in rows],
                )
                dst.commit()
                if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise TransferError("snapshot_integrity_failed")
                event_ids = [row["event_id"] for row in rows]
                event_count = len(event_ids)
            finally:
                dst.close()
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        finally:
            src.close()
        expected_readback_hash = self._expected_readback_hash(tmp)
        os.replace(tmp, target)
        self._fsync_dir(self.spool_dir)
        meta = {
            "batch_id": batch_id, "sha256": self.sha(target),
            "byte_count": target.stat().st_size, "event_count": event_count,
            "event_ids": event_ids, "expected_readback_hash": expected_readback_hash,
            "created_at": utc_now(), "path": str(target), "status": "PENDING_ACK",
        }
        if snapshot_cutoff is not None:
            meta["snapshot_cutoff_utc"] = snapshot_cutoff
            meta["selection_scope"] = selection_scope or "atlas_received_at_snapshot_v1"
        self._atomic_json(manifest_path, meta)
        return meta

    def acknowledge_and_purge(self, batch_id, ack):
        """Validate ACK and purge only the local snapshot/manifest, never source rows."""
        manifest_path = self.spool_dir / (batch_id + ".manifest.json")
        target = self.spool_dir / (batch_id + ".sqlite3")
        if not manifest_path.exists():
            raise TransferError("manifest_not_found")
        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        self._validate_ack(batch_id, meta, ack)
        if not target.exists():
            raise TransferError("batch_file_missing")
        if self.sha(target) != meta["sha256"] or target.stat().st_size != meta["byte_count"]:
            raise TransferError("local_batch_changed_pending_preserved")

        ack_path = self.spool_dir / (batch_id + ".ack.json")
        self._atomic_json(ack_path, ack)
        self._finish_purge(batch_id, meta, ack_path)
        return {
            "status": "ARCHIVED_ACKNOWLEDGED_BATCH",
            "batch_id": batch_id,
            "source_db_preserved": str(self.source_db),
            "source_rows_deleted": 0,
            "source_database_modified": False,
            "receipt": str(self.completed_dir / (batch_id + ".ack.json")),
        }

    def _finish_purge(self, batch_id, meta, ack_path):
        """Archive acknowledged spool artifacts; the source database is immutable here."""
        target = self.spool_dir / (batch_id + ".sqlite3")
        manifest_path = self.spool_dir / (batch_id + ".manifest.json")
        if target.exists():
            if self.sha(target) != meta["sha256"] or target.stat().st_size != meta["byte_count"]:
                raise TransferError("local_batch_changed_pending_preserved")
            target.unlink()
        if manifest_path.exists():
            # Preserve the exact event-ID lineage alongside the ACK for later audits.
            archived_manifest = self.completed_dir / (batch_id + ".manifest.json")
            if archived_manifest.exists():
                existing = json.loads(archived_manifest.read_text(encoding="utf-8"))
                if existing.get("sha256") != meta.get("sha256") or existing.get("event_ids") != meta.get("event_ids"):
                    raise TransferError("completed_manifest_conflict")
            else:
                self._atomic_json(archived_manifest, meta)
            manifest_path.unlink()
        self._fsync_dir(self.spool_dir)
        destination = self.completed_dir / (batch_id + ".ack.json")
        os.replace(ack_path, destination)
        self._fsync_dir(self.completed_dir)

    def recover_acknowledged_purges(self):
        for ack_path in self.spool_dir.glob("*.ack.json"):
            batch_id = ack_path.name[:-9]
            manifest_path = self.spool_dir / (batch_id + ".manifest.json")
            target = self.spool_dir / (batch_id + ".sqlite3")
            if not manifest_path.exists():
                if not target.exists():
                    destination = self.completed_dir / (batch_id + ".ack.json")
                    if not destination.exists():
                        os.replace(ack_path, destination)
                        self._fsync_dir(self.completed_dir)
                continue
            try:
                meta = json.loads(manifest_path.read_text(encoding="utf-8"))
                ack = json.loads(ack_path.read_text(encoding="utf-8"))
                self._validate_ack(batch_id, meta, ack)
                self._finish_purge(batch_id, meta, ack_path)
            except (OSError, ValueError, TransferError, KeyError, json.JSONDecodeError):
                continue

    def upload_batch(self, batch_id, receiver_url, chunk_size=64 * 1024):
        """Disabled legacy uploader; use the source-retained incremental exporter."""
        raise TransferError(
            "legacy_transfer_manager_disabled_use_source_retained_incremental_exporter"
        )
