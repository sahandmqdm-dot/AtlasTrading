from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from scripts.android.futures_l2_continuity_audit import build_report


def _db(path, snapshots):
    db = sqlite3.connect(path)
    db.executescript("""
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
    for symbol, ts, authorized, depth in snapshots:
        stamp = ts.isoformat()
        db.execute(
            "INSERT INTO futures_l2_snapshot_metadata VALUES(?,?,?,?,?,?,?,?,?,?)",
            (symbol, stamp, stamp, "bitget_linear", stamp, "ATOMIC_REST_FULL_SNAPSHOT",
             "NOT_APPLICABLE_TO_ATOMIC_SNAPSHOT_NO_DELTA_STREAM", 0.2,
             "FUTURES_LINEAR_USDT_PERPETUAL", authorized),
        )
        for side in ("bid", "ask"):
            for level in range(depth):
                db.execute(
                    "INSERT INTO order_book_levels VALUES(?,?,?,?,?,?,?)",
                    (symbol, stamp, "bitget_linear", side, level, str(100-level), "1"),
                )
    db.commit()
    db.close()


def test_audit_excludes_revoked_and_requires_minimum_observation_span(tmp_path):
    path = tmp_path / "l2.sqlite"
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    _db(path, [
        ("BTCUSDT", start, 1, 2),
        ("BTCUSDT", start + timedelta(seconds=10), 1, 2),
        ("BTCUSDT", start + timedelta(seconds=20), 0, 2),
    ])
    report = build_report(str(path), ["BTCUSDT"], expected_interval=10,
                          max_gap=30, min_depth=2, min_span_hours=1)
    item = report["symbols"]["BTCUSDT"]
    assert item["authorized_futures_snapshots"] == 2
    assert item["revoked_or_non_futures_rows"] == 1
    assert item["depth_coverage_ratio"] == 1.0
    assert item["temporal_gate_pass"] is False
    assert report["overall"]["strategy_promotion_eligible"] is False


def test_audit_passes_only_when_span_gap_and_depth_are_valid(tmp_path):
    path = tmp_path / "l2.sqlite"
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    _db(path, [
        ("ETHUSDT", start, 1, 2),
        ("ETHUSDT", start + timedelta(minutes=30), 1, 2),
        ("ETHUSDT", start + timedelta(hours=1), 1, 2),
    ])
    report = build_report(str(path), ["ETHUSDT"], expected_interval=1800,
                          max_gap=1800, min_depth=2, min_span_hours=1)
    item = report["symbols"]["ETHUSDT"]
    assert item["temporal_gate_pass"] is True
    assert item["depth_gate_pass"] is True
    assert report["overall"]["strategy_promotion_eligible"] is False
