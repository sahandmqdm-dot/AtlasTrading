import json
import sqlite3
from pathlib import Path

import pytest
from atlas_edge.transfer import TransferError, TransferManager


def source_db(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE market_events(event_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL)")
    db.execute("INSERT INTO market_events VALUES('e1', '{\"p\":\"1\"}')")
    db.commit()
    db.close()


def exact_ack(meta):
    return {
        "batch_id": meta["batch_id"],
        "sha256": meta["sha256"],
        "byte_count": meta["byte_count"],
        "imported_event_count": meta["event_count"],
        "readback_hash": meta["expected_readback_hash"],
        "status": "IMPORTED",
        "acknowledged_at": "2026-12-20T20:00:00+00:00",
    }


def test_exact_ack_required_before_purge(tmp_path):
    source = tmp_path / "source.sqlite3"
    source_db(source)
    manager = TransferManager(source, tmp_path / "spool")
    meta = manager.create_batch("batch-test-001")
    target = Path(meta["path"])
    source_hash_before = TransferManager.sha(source)

    with pytest.raises(TransferError):
        manager.acknowledge_and_purge("batch-test-001", {
            **exact_ack(meta), "imported_event_count": 0
        })
    with pytest.raises(TransferError, match="readback_hash_mismatch"):
        manager.acknowledge_and_purge("batch-test-001", {
            **exact_ack(meta), "readback_hash": "b" * 64
        })
    assert target.exists()
    assert source.exists()

    result = manager.acknowledge_and_purge("batch-test-001", exact_ack(meta))
    assert result["status"] == "ARCHIVED_ACKNOWLEDGED_BATCH"
    assert result["source_rows_deleted"] == 0
    assert result["source_database_modified"] is False
    assert not target.exists()
    assert not (manager.spool_dir / "batch-test-001.manifest.json").exists()
    assert Path(result["receipt"]).exists()
    archived_manifest = manager.completed_dir / "batch-test-001.manifest.json"
    assert archived_manifest.exists()
    archived = json.loads(archived_manifest.read_text(encoding="utf-8"))
    assert archived["event_ids"] == meta["event_ids"]
    assert archived["sha256"] == meta["sha256"]
    assert source.exists()
    with sqlite3.connect(source) as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1
    assert TransferManager.sha(source) == source_hash_before


def test_acknowledged_purge_recovers_after_interruption(tmp_path):
    source = tmp_path / "source.sqlite3"
    source_db(source)
    manager = TransferManager(source, tmp_path / "spool")
    source_hash_before = TransferManager.sha(source)
    meta = manager.create_batch("batch-test-002")
    ack = exact_ack(meta)
    ack_path = manager.spool_dir / "batch-test-002.ack.json"
    manager._atomic_json(ack_path, ack)
    Path(meta["path"]).unlink()  # simulate crash after snapshot deletion

    recovered = TransferManager(source, manager.spool_dir)
    assert not (recovered.spool_dir / "batch-test-002.manifest.json").exists()
    assert (recovered.completed_dir / "batch-test-002.ack.json").exists()
    assert source.exists()
    with sqlite3.connect(source) as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1
    assert TransferManager.sha(source) == source_hash_before


def test_receiver_endpoint_is_allowlisted(tmp_path):
    source = tmp_path / "source.sqlite3"
    source_db(source)
    manager = TransferManager(source, tmp_path / "spool")
    manager.create_batch("batch-test-003")
    with pytest.raises(TransferError, match="legacy_transfer_manager_disabled"):
        manager.upload_batch("batch-test-003", "http://127.0.0.1:8789/v2/events")
    assert (manager.spool_dir / "batch-test-003.sqlite3").exists()


def test_receiver_v1_and_test_ports_are_rejected(tmp_path):
    source = tmp_path / "source.sqlite3"
    source_db(source)
    manager = TransferManager(source, tmp_path / "spool")
    manager.create_batch("batch-test-004")
    for url in (
        "http://100.75.247.95:8789/v2/events",
        "http://100.75.247.95:8791/v2/events",
    ):
        with pytest.raises(TransferError, match="legacy_transfer_manager_disabled"):
            manager.upload_batch("batch-test-004", url)
    assert (manager.spool_dir / "batch-test-004.sqlite3").exists()