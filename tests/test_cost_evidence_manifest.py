from datetime import UTC, datetime, timedelta
import sqlite3

from atlas.research.cost_evidence_manifest import build_cost_evidence_manifest


def make_db(path, *, count=361, gap_at=None, authorized=1, source="bitget_linear_ws"):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE candles(
            symbol TEXT, timeframe TEXT, timestamp TEXT, open TEXT, high TEXT,
            low TEXT, close TEXT, volume TEXT, source TEXT,
            PRIMARY KEY(symbol,timeframe,timestamp));
        CREATE TABLE funding_settlements(
            symbol TEXT, timestamp TEXT, funding_rate TEXT, source TEXT, receive_ts TEXT,
            PRIMARY KEY(symbol,timestamp,source));
        CREATE TABLE futures_l2_snapshot_metadata(
            symbol TEXT, exchange_ts TEXT, receive_ts TEXT, source TEXT,
            processing_ts TEXT, snapshot_mode TEXT, sequence_quality TEXT,
            exchange_age_seconds REAL, market_scope TEXT, execution_authorized INTEGER,
            PRIMARY KEY(symbol,exchange_ts,source));
        CREATE TABLE order_book_snapshots(
            symbol TEXT, timestamp TEXT, best_bid TEXT, best_ask TEXT,
            bid_size TEXT, ask_size TEXT, mid_price TEXT, spread_bps TEXT, source TEXT,
            PRIMARY KEY(symbol,timestamp,source));
        CREATE TABLE order_book_levels(
            symbol TEXT, timestamp TEXT, source TEXT, side TEXT, level INTEGER,
            price TEXT, quantity TEXT,
            PRIMARY KEY(symbol,timestamp,source,side,level));
        CREATE TABLE futures_market_observations(
            event_id TEXT PRIMARY KEY, provider TEXT, symbol TEXT, market_type TEXT,
            event_type TEXT, exchange_ts TEXT, receive_ts TEXT, processing_ts TEXT,
            quality_status TEXT, payload_json TEXT);
    """)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(count):
        if gap_at is not None and i >= gap_at:
            stamp = start + timedelta(seconds=10 * (i + 60))
        else:
            stamp = start + timedelta(seconds=10 * i)
        iso = stamp.isoformat()
        db.execute("INSERT INTO futures_l2_snapshot_metadata VALUES(?,?,?,?,?,?,?,?,?,?)", (
            "BTCUSDT", iso, iso, source, iso, "WS", "SEQUENCE_CONTIGUOUS",
            0.2, "FUTURES_LINEAR_USDT_PERPETUAL", authorized,
        ))
        db.execute("INSERT INTO order_book_snapshots VALUES(?,?,?,?,?,?,?,?,?)", (
            "BTCUSDT", iso, "99", "101", "2", "3", "100", "200", source,
        ))
        for side, base in (("bid", 99.0), ("ask", 101.0)):
            for level in range(10):
                price = base - level * 0.1 if side == "bid" else base + level * 0.1
                db.execute("INSERT INTO order_book_levels VALUES(?,?,?,?,?,?,?)", (
                    "BTCUSDT", iso, source, side, level, str(price), "2",
                ))
        db.execute("INSERT INTO futures_market_observations VALUES(?,?,?,?,?,?,?,?,?,?)", (
            f"mark-{i}", "bitget", "BTCUSDT", "linear_perpetual", "mark", iso,
            iso, iso, "FRESH", '{"mark_price":100.0}',
        ))
    # The candle series is source-specific and aligned to the capture interval.
    for i in range(5):
        stamp = start + timedelta(minutes=15 * i)
        db.execute("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", (
            "BTCUSDT", "15m", stamp.isoformat(), "100", "102", "99", "101",
            "10", "bitget",
        ))
    db.execute("INSERT INTO funding_settlements VALUES(?,?,?,?,?)", (
        "BTCUSDT", start.isoformat(), "0.0001", "bitget", start.isoformat(),
    ))
    db.commit()
    db.close()
    return start


def build(path, now, **overrides):
    options = {
        "venue_id": "bitget", "candle_source": "bitget",
        "funding_source": "bitget", "l2_source": "bitget_linear_ws",
        "mark_source": "bitget", "timeframe": "15m", "now": now,
        "min_l2_hours": 0.5, "expected_interval_seconds": 10,
        "min_density": 0.9, "max_gap_seconds": 20,
        "stale_after_seconds": 120,
    }
    options.update(overrides)
    return build_cost_evidence_manifest(path, ["BTCUSDT"], **options)


def test_manifest_reads_only_authorized_contiguous_futures_l2(tmp_path):
    path = tmp_path / "research.sqlite"
    start = make_db(path)
    now = start + timedelta(hours=1)
    report = build(path, now)
    row = report["symbols"][0]
    assert row["l2_coverage"]["snapshot_count"] == 361
    assert row["l2_coverage"]["observation_density"] == 1.0
    assert row["l2_coverage"]["depth_sample_verified"] is True
    assert row["l2_coverage"]["depth_valid_sample_count"] == row["l2_coverage"]["depth_sample_count"]
    assert row["l2_coverage"]["required_depth_levels_per_side"] == 10
    assert row["mark_price"]["valid_observation_count"] > 0
    assert row["mark_price"]["same_venue"] is True
    assert row["ohlcv"]["count"] == 5
    assert row["funding"]["realized_settlement_count"] == 1
    assert row["data_fingerprint"]
    assert row["eligible_for_costed_oos"] is False
    assert "FEE_TIER_NOT_VERIFIED" in row["reasons"]
    assert report["execution_authorized"] is False
    assert report["live_trading_enabled"] is False


def test_manifest_rejects_unauthorized_or_wrong_source_l2(tmp_path):
    path = tmp_path / "research.sqlite"
    start = make_db(path, authorized=0)
    report = build(path, start + timedelta(hours=1))
    row = report["symbols"][0]
    assert row["l2_coverage"]["snapshot_count"] == 0
    assert "NO_AUTHORIZED_CONTIGUOUS_FUTURES_L2" in row["reasons"]

    wrong = build(path, start + timedelta(hours=1), l2_source="bybit_linear")
    assert wrong["symbols"][0]["l2_coverage"]["snapshot_count"] == 0


def test_manifest_separates_historical_gap_from_latest_contiguous_segment(tmp_path):
    path = tmp_path / "research.sqlite"
    start = make_db(path, count=120, gap_at=60)
    report = build(path, start + timedelta(hours=1))
    row = report["symbols"][0]
    coverage = row["l2_coverage"]
    assert coverage["archive_max_gap_seconds"] > 20
    assert coverage["historical_gap_count"] == 1
    assert coverage["archive_snapshot_count"] == 120
    assert coverage["snapshot_count"] == 60
    assert coverage["max_gap_seconds"] <= 20
    assert "EXCESSIVE_L2_COLLECTION_GAP" not in row["reasons"]
    assert "INSUFFICIENT_FORWARD_L2_DURATION" in row["reasons"]


def test_manifest_blocks_stale_capture_and_insufficient_duration(tmp_path):
    path = tmp_path / "research.sqlite"
    start = make_db(path)
    report = build(path, start + timedelta(hours=2), min_l2_hours=168)
    reasons = report["symbols"][0]["reasons"]
    assert "INSUFFICIENT_FORWARD_L2_DURATION" in reasons
    assert "L2_CAPTURE_STALE" in reasons


def test_manifest_source_isolation_for_funding_and_ohlcv(tmp_path):
    path = tmp_path / "research.sqlite"
    start = make_db(path)
    report = build(path, start + timedelta(hours=1), funding_source="bybit")
    assert report["symbols"][0]["funding"]["realized_settlement_count"] == 0
    assert report["symbols"][0]["sources"]["funding"] == "bybit"


def test_manifest_fingerprint_is_deterministic_for_same_database_and_policy(tmp_path):
    path = tmp_path / "research.sqlite"
    start = make_db(path)
    first = build(path, start + timedelta(hours=1))
    second = build(path, start + timedelta(hours=1, seconds=1))
    assert first["manifest_fingerprint"] == second["manifest_fingerprint"]
    assert first["symbols"][0]["data_fingerprint"] == second["symbols"][0]["data_fingerprint"]


def test_manifest_rejects_naive_clock_and_bad_thresholds(tmp_path):
    path = tmp_path / "research.sqlite"
    make_db(path)
    try:
        build(path, datetime(2026, 1, 1))
        assert False, "naive datetime should fail"
    except ValueError as exc:
        assert "timezone-aware" in str(exc)
    try:
        build(path, datetime(2026, 1, 1, tzinfo=UTC), min_density=1.5)
        assert False, "invalid density should fail"
    except ValueError as exc:
        assert "density" in str(exc)


def test_manifest_blocks_missing_depth_in_deterministic_sample(tmp_path):
    path = tmp_path / "research.sqlite"
    start = make_db(path)
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM order_book_levels WHERE symbol=? AND timestamp=? AND source=? AND side='ask' AND level=9",
                   ("BTCUSDT", start.isoformat(), "bitget_linear_ws"))
    report = build(path, start + timedelta(hours=1))
    row = report["symbols"][0]
    assert row["l2_coverage"]["depth_sample_verified"] is False
    assert "INCOMPLETE_DEPTH_IN_L2_SAMPLE" in row["reasons"]


def test_manifest_rejects_cross_venue_mark_source(tmp_path):
    path = tmp_path / "research.sqlite"
    make_db(path)
    try:
        build(path, datetime(2026, 1, 1, 1, tzinfo=UTC), mark_source="bybit")
        assert False, "cross-venue Mark Price must be rejected"
    except ValueError as exc:
        assert "must match the selected venue" in str(exc)
