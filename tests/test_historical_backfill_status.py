import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from atlas.research.historical_backfill_status import build_historical_backfill_status


def make_db(path, rows):
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE candles (symbol TEXT, timeframe TEXT, timestamp TEXT, "
            "open TEXT, high TEXT, low TEXT, close TEXT, volume TEXT, source TEXT)"
        )
        db.execute(
            "CREATE TABLE candle_conflicts (symbol TEXT, timeframe TEXT, timestamp TEXT, source TEXT, "
            "stored_payload TEXT, incoming_payload TEXT, first_seen TEXT, last_seen TEXT, occurrences INTEGER)"
        )
        db.executemany("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", rows)


def test_status_is_source_isolated_and_reports_history_and_freshness(tmp_path):
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    rows = []
    for n in range(1, 61):
        stamp = now - timedelta(minutes=n)
        rows.append(("BTCUSDT", "1m", stamp.isoformat(), "1", "1", "1", "1", "1", "bitget"))
    # Another venue must not inflate Bitget coverage.
    rows.append(("BTCUSDT", "1m", (now - timedelta(minutes=61)).isoformat(),
                 "1", "1", "1", "1", "1", "bybit"))
    path = tmp_path / "research.sqlite3"
    make_db(path, rows)

    report = build_historical_backfill_status(
        path, ("BTCUSDT",), timeframes=("1m",), source="bitget", now=now, hours=1
    )

    item = report["reports"][0]
    assert item["observed_closed_bars"] == 59  # latest candle is inside the 3s close grace
    assert item["history_status"] == "PARTIAL"
    assert item["freshness"] == "FRESH"
    assert item["execution_authorized"] is False
    assert report["dispatch_enabled"] is False


def test_status_does_not_claim_complete_when_history_has_gaps(tmp_path):
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    rows = []
    for n in (1, 2, 4, 5, 6):
        stamp = now - timedelta(minutes=n)
        rows.append(("BTCUSDT", "1m", stamp.isoformat(), "1", "1", "1", "1", "1", "bitget"))
    path = tmp_path / "research.sqlite3"
    make_db(path, rows)

    item = build_historical_backfill_status(
        path, ("BTCUSDT",), timeframes=("1m",), now=now, hours=1
    )["reports"][0]

    assert item["missing_intervals"] >= 1
    assert item["history_status"] == "PARTIAL"


def test_status_requires_timezone_aware_now(tmp_path):
    path = tmp_path / "research.sqlite3"
    make_db(path, [])
    with pytest.raises(ValueError, match="timezone-aware"):
        build_historical_backfill_status(
            path, ("BTCUSDT",), timeframes=("1m",), now=datetime(2026, 12, 4), hours=1
        )


def test_status_excludes_quarantined_candle_and_reports_conflict(tmp_path):
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    rows = []
    for n in range(1, 61):
        stamp = now - timedelta(minutes=n)
        rows.append(("BTCUSDT", "1m", stamp.isoformat(), "1", "1", "1", "1", "1", "bitget"))
    path = tmp_path / "conflicted.sqlite3"
    make_db(path, rows)
    conflicted = (now - timedelta(minutes=10)).isoformat()
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO candle_conflicts VALUES(?,?,?,?,?,?,?,?,?)",
            ("BTCUSDT", "1m", conflicted, "bitget", '["1"]', '["2"]',
             now.isoformat(), now.isoformat(), 1),
        )

    item = build_historical_backfill_status(
        path, ("BTCUSDT",), timeframes=("1m",), now=now, hours=1
    )["reports"][0]

    assert item["conflict_count"] == 1
    assert item["missing_intervals"] == 1
    assert item["history_status"] == "PARTIAL"
