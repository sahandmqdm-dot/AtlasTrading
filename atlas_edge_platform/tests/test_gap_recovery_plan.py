import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "deploy" / "gap_recovery_plan.py"
SPEC = importlib.util.spec_from_file_location("gap_recovery_plan", MODULE_PATH)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def make_db(path):
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE market_events(
        event_id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, market_type TEXT,
        kind TEXT, is_backfill INTEGER, observed_at TEXT, available_at TEXT,
        received_at TEXT, exchange_ts_ms INTEGER, snapshot_id TEXT,
        source TEXT, payload_json TEXT)""")
    return conn


def add_event(conn, event_id, kind, *, snapshot="snap-1", backfill=0,
              source="nobitex.margin", exchange_ts=1000,
              observed="2026-12-25T13:18:00+00:00",
              available="2026-12-25T13:18:00.100+00:00",
              received="2026-12-25T13:18:00.200+00:00"):
    conn.execute("""INSERT INTO market_events VALUES(
        ?, 'nobitex','BTCUSDT','MARGIN',?,?, ?,?,?, ?,?,?,?)""",
        (event_id, kind, backfill, observed, available, received,
         exchange_ts, snapshot if kind == "ORDERBOOK" else None,
         source, json.dumps({"id": event_id})))


def invoke(monkeypatch, capsys, db_path, *extra):
    monkeypatch.setattr(sys, "argv", [
        "gap_recovery_plan.py", "--db", str(db_path),
        "--start", "2026-12-25T13:18:00+00:00",
        "--end", "2026-12-25T18:07:00+00:00",
        "--dry-run", *extra,
    ])
    assert mod.main() == 0
    return json.loads(capsys.readouterr().out)


def test_gap_plan_is_read_only_and_selects_valid_rows(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "events.sqlite3"
    conn = make_db(db_path)
    add_event(conn, "ob-1", "ORDERBOOK")
    add_event(conn, "trade-1", "TRADE")
    conn.commit()
    conn.close()

    result = invoke(monkeypatch, capsys, db_path)
    assert result["status"] == "DRY_RUN_ONLY"
    assert result["window_rows"] == 2
    assert result["eligible_event_count"] == 2
    assert result["rejected_event_count"] == 0
    assert result["transfer_performed"] is False
    assert result["source_rows_deleted"] is False
    check = sqlite3.connect(db_path)
    assert check.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 2
    check.close()


def test_gap_plan_rejects_bad_lineage_and_backfill(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "events.sqlite3"
    conn = make_db(db_path)
    add_event(conn, "good", "TRADE")
    add_event(conn, "backfill", "TRADE", backfill=1)
    add_event(conn, "no-source", "TRADE", source="")
    add_event(conn, "bad-order", "TRADE",
              available="2026-12-25T13:17:59+00:00")
    add_event(conn, "no-snapshot", "ORDERBOOK", snapshot=None)
    conn.commit()
    conn.close()

    result = invoke(monkeypatch, capsys, db_path)
    assert result["eligible_event_count"] == 1
    assert result["rejected_event_count"] == 4
    assert result["rejection_reasons"] == {
        "BACKFILL": 1,
        "PIT_ORDER_INVALID": 1,
        "SNAPSHOT_ID_MISSING": 1,
        "SOURCE_MISSING": 1,
    }


def test_gap_plan_rejects_naive_timezone(tmp_path, monkeypatch):
    db_path = tmp_path / "events.sqlite3"
    conn = make_db(db_path)
    conn.close()
    monkeypatch.setattr(sys, "argv", [
        "gap_recovery_plan.py", "--db", str(db_path),
        "--start", "2026-12-25T13:18:00",
        "--end", "2026-12-25T18:07:00+00:00",
        "--dry-run",
    ])
    with pytest.raises(ValueError, match="timezone_required"):
        mod.main()