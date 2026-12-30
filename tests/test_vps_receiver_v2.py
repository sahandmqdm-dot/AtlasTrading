from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vps_receiver_v2.py"
SPEC = importlib.util.spec_from_file_location("atlas_vps_receiver_v2_test", SCRIPT)
receiver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(receiver)


PRODUCTION_DB = receiver.DEFAULT_MARKET_DATA_DB.resolve()


@pytest.fixture(autouse=True)
def forbid_production_db(monkeypatch):
    """Fail any receiver test that tries to open the canonical market database."""
    real_connect = sqlite3.connect
    attempts = []

    def guarded_connect(database, *args, **kwargs):
        if PRODUCTION_DB.name in str(database) and "runtime" in str(database):
            attempts.append(str(database))
            raise RuntimeError("production database is forbidden in tests")
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    yield
    assert not attempts, f"test tried to open the production database: {attempts}"


def make_snapshot(path):
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE market_events(
        event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
        market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
        received_at TEXT NOT NULL, available_at TEXT NOT NULL, observed_at TEXT NOT NULL,
        source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
        sequence TEXT, snapshot_id TEXT, is_backfill INTEGER NOT NULL)""")
    db.execute(
        """INSERT INTO market_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            "http-evt-1",
            "bitget",
            "BTCUSDT",
            "PERPETUAL",
            "ticker",
            1797800000000,
            "2026-12-20T18:00:00+00:00",
            "2026-12-20T18:00:00.010+00:00",
            "2026-12-20T18:00:00.005+00:00",
            "public_ws",
            json.dumps({"last": "100.5"}),
            1,
            "12",
            "snap-http-1",
            0,
        ),
    )
    db.commit()
    db.close()
    return path.read_bytes()


@pytest.fixture
def receiver_server(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver, "ALLOWED_PEER", "127.0.0.1")
    monkeypatch.setattr(receiver, "STAGING", tmp_path / "staging")
    db_path = tmp_path / "canonical.sqlite3"
    monkeypatch.setattr(receiver, "DATABASE_PATH", db_path)
    server = receiver.ReceiverServer(("127.0.0.1", 0), receiver.ReceiverHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", db_path
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def post(base, body, batch_id, digest=None):
    digest = digest or hashlib.sha256(body).hexdigest()
    req = urllib.request.Request(
        base + "/v2/events",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(body)),
            "X-Batch-ID": batch_id,
            "X-Content-SHA256": digest,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_receiver_v2_imports_and_replays_idempotently(receiver_server, tmp_path):
    base, db_path = receiver_server
    body = make_snapshot(tmp_path / "source.sqlite3")
    status, first = post(base, body, "receiver-batch-01")
    status2, second = post(base, body, "receiver-batch-01")

    assert status == 200 and first["status"] == "IMPORTED"
    assert status2 == 200 and second["status"] == "IMPORTED"
    assert first["readback_hash"] == second["readback_hash"]
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1
        assert db.execute("SELECT status FROM ingestion_batches").fetchone()[0] == "IMPORTED"


def test_receiver_v2_hash_mismatch_never_imports(receiver_server, tmp_path):
    base, db_path = receiver_server
    body = make_snapshot(tmp_path / "source.sqlite3")
    status, result = post(base, body, "receiver-batch-02", "0" * 64)

    assert status == 422
    assert result["ok"] is False
    if db_path.exists():
        with sqlite3.connect(db_path) as db:
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert (
                "ingestion_batches" not in tables
                or db.execute("SELECT COUNT(*) FROM ingestion_batches").fetchone()[0] == 0
            )


def test_receiver_v2_lost_ack_is_recoverable_by_replay(receiver_server, tmp_path, monkeypatch):
    base, db_path = receiver_server
    body = make_snapshot(tmp_path / "source.sqlite3")
    original_reply = receiver.ReceiverHandler.reply
    dropped = {"done": False}

    def drop_first_imported_ack(self, status, payload):
        if payload.get("status") == "IMPORTED" and not dropped["done"]:
            dropped["done"] = True
            raise ConnectionResetError("simulated client disconnect after commit")
        return original_reply(self, status, payload)

    monkeypatch.setattr(receiver.ReceiverHandler, "reply", drop_first_imported_ack)
    status, _ = post(base, body, "receiver-batch-03")
    assert dropped["done"] is True
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1
        assert db.execute("SELECT status FROM ingestion_batches").fetchone()[0] == "IMPORTED"

    monkeypatch.setattr(receiver.ReceiverHandler, "reply", original_reply)
    replay_status, replay = post(base, body, "receiver-batch-03")
    assert replay_status == 200 and replay["status"] == "IMPORTED"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1
