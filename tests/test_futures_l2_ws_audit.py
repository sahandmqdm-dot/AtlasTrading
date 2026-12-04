import sqlite3
from datetime import datetime, timedelta, timezone

from scripts.android.futures_l2_ws_audit import build_report


def make_db(path, *, invalid_after_snapshot=False, depth=50):
    now = datetime.now(timezone.utc)
    snapshot_at = now - timedelta(seconds=2)
    update_at = now - timedelta(seconds=1)
    exchange_ts = update_at.isoformat()
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE futures_l2_ws_sequence_events (
            symbol TEXT, source TEXT, exchange_ts TEXT, receive_ts TEXT,
            action TEXT, seq TEXT, pseq TEXT, sequence_valid INTEGER, reason TEXT
        );
        CREATE TABLE futures_l2_snapshot_metadata (
            symbol TEXT, exchange_ts TEXT, receive_ts TEXT, source TEXT,
            processing_ts TEXT, snapshot_mode TEXT, sequence_quality TEXT,
            exchange_age_seconds REAL, market_scope TEXT, execution_authorized INTEGER
        );
        CREATE TABLE order_book_levels (
            symbol TEXT, timestamp TEXT, source TEXT, side TEXT,
            level INTEGER, price TEXT, quantity TEXT
        );
    """)
    db.executemany("INSERT INTO futures_l2_ws_sequence_events VALUES(?,?,?,?,?,?,?,?,?)", [
        ("BTCUSDT", "bitget_linear_ws", snapshot_at.isoformat(), snapshot_at.isoformat(),
         "snapshot", "100", "0", 1, "sequence_contiguous"),
        ("BTCUSDT", "bitget_linear_ws", exchange_ts, update_at.isoformat(),
         "update", "101", "100", 0 if invalid_after_snapshot else 1,
         "sequence_gap" if invalid_after_snapshot else "sequence_contiguous"),
    ])
    db.execute("INSERT INTO futures_l2_snapshot_metadata VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("BTCUSDT", exchange_ts, update_at.isoformat(), "bitget_linear_ws",
                now.isoformat(), "WEBSOCKET_BOOKS50_INCREMENTAL_MATERIALIZED",
                "SEQUENCE_CONTIGUOUS", 0.2, "FUTURES_LINEAR_USDT_PERPETUAL", 1))
    for side in ("bid", "ask"):
        for i in range(depth):
            price = 100-i if side == "bid" else 101+i
            db.execute("INSERT INTO order_book_levels VALUES(?,?,?,?,?,?,?)",
                       ("BTCUSDT", exchange_ts, "bitget_linear_ws", side, i, str(price), "1"))
    db.commit()
    db.close()


def test_ws_audit_passes_contiguous_fresh_full_depth(tmp_path):
    path = tmp_path / "ws.sqlite"
    make_db(path)
    report = build_report(str(path), ["BTCUSDT"], max_age_seconds=10, min_depth=50)
    assert report["symbols"]["BTCUSDT"]["execution_data_gate_pass"] is True
    assert report["symbols"]["BTCUSDT"]["historical_capture_gate_pass"] is False
    assert report["overall"]["strategy_promotion_eligible"] is False


def test_ws_audit_fails_when_gap_occurs_after_last_snapshot(tmp_path):
    path = tmp_path / "ws_gap.sqlite"
    make_db(path, invalid_after_snapshot=True)
    report = build_report(str(path), ["BTCUSDT"], max_age_seconds=10, min_depth=50)
    assert report["symbols"]["BTCUSDT"]["sequence_integrity_pass"] is False
    assert report["overall"]["execution_data_gate_pass"] is False


def test_ws_audit_fails_incomplete_depth(tmp_path):
    path = tmp_path / "ws_depth.sqlite"
    make_db(path, depth=10)
    report = build_report(str(path), ["BTCUSDT"], max_age_seconds=10, min_depth=50)
    assert report["symbols"]["BTCUSDT"]["depth_pass"] is False


def test_ws_audit_historical_gate_requires_minimum_span(tmp_path):
    path = tmp_path / "ws_span.sqlite"
    make_db(path)
    report = build_report(str(path), ["BTCUSDT"], min_span_hours=1)
    row = report["symbols"]["BTCUSDT"]
    assert row["persisted_span_seconds"] == 0
    assert row["temporal_coverage_pass"] is False
    assert row["historical_capture_gate_pass"] is False
