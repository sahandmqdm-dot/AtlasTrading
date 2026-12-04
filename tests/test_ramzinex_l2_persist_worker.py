from datetime import UTC, datetime
import sqlite3

from atlas.research.ohlcv_store import OHLCVDatasetStore
from scripts.android.ramzinex_l2_persist_worker import _init_metadata, normalize_record, persist_record


def make_record():
    now = datetime.now(UTC)
    stamp = int(now.timestamp() * 1000)
    return {
        "status": "OK",
        "symbol": "BTC",
        "timestamp": now.isoformat(),
        "order_book": {
            "retrieved_at": now.isoformat(),
            "bids": [
                {"price": "100", "amount": "2", "timestamp_ms": stamp},
                {"price": "99", "amount": "3", "timestamp_ms": stamp},
            ],
            "asks": [
                {"price": "101", "amount": "2", "timestamp_ms": stamp},
                {"price": "102", "amount": "3", "timestamp_ms": stamp},
            ],
        },
    }


def test_normalize_ramzinex_l2_marks_spot_scope_and_timestamp_provenance():
    record = make_record()
    store_row, metadata = normalize_record(record)
    assert store_row["symbol"] == "BTC"
    assert store_row["source"] == "ramzinex_spot"
    assert len(store_row["bids"]) == 2 and len(store_row["asks"]) == 2
    assert metadata["exchange_timestamp_quality"] == "SNAPSHOT_TIMESTAMP_UNAVAILABLE"
    assert metadata["exchange_ts_ms"] is None
    assert metadata["sequence_quality"] == "NOT_PROVIDED_BY_REST_ENDPOINT"
    assert metadata["execution_authorized"] is False
    assert "NOT_FUTURES" in metadata["market_scope"]


def test_normalize_ramzinex_l2_flags_missing_exchange_timestamps():
    record = make_record()
    for side in ("bids", "asks"):
        for level in record["order_book"][side]:
            level["timestamp_ms"] = None
    _, metadata = normalize_record(record)
    assert metadata["exchange_timestamp_quality"] == "SNAPSHOT_TIMESTAMP_UNAVAILABLE"
    assert metadata["exchange_ts_ms"] is None


def test_normalize_ramzinex_l2_does_not_infer_snapshot_freshness_from_order_timestamps():
    record = make_record()
    stale = int((datetime.now(UTC).timestamp() - 60) * 1000)
    for side in ("bids", "asks"):
        for level in record["order_book"][side]:
            level["timestamp_ms"] = stale
    _, metadata = normalize_record(record)
    assert metadata["exchange_timestamp_quality"] == "SNAPSHOT_TIMESTAMP_UNAVAILABLE"


def test_persist_ramzinex_l2_is_idempotent_and_keeps_provenance(tmp_path):
    db_path = tmp_path / "research.sqlite3"
    store = OHLCVDatasetStore(db_path)
    _init_metadata(db_path)
    record = make_record()
    assert persist_record(store, db_path, record) == "inserted"
    assert persist_record(store, db_path, record) == "already_present"
    levels = store.get_order_book_levels("BTC", source="ramzinex_spot")
    assert len(levels) == 1
    assert len(levels[0]["bids"]) == 2 and len(levels[0]["asks"]) == 2
    with sqlite3.connect(db_path) as db:
        count = db.execute("SELECT COUNT(*) FROM order_book_snapshot_metadata").fetchone()[0]
        scope = db.execute("SELECT market_scope FROM order_book_snapshot_metadata").fetchone()[0]
    assert count == 1
    assert scope == "SPOT_SHADOW_ONLY_NOT_FUTURES_EXECUTION_EVIDENCE"


def test_normalize_ramzinex_l2_sorts_legacy_levels_without_dropping_depth():
    record = make_record()
    record["order_book"]["asks"].reverse()
    record["order_book"]["bids"].reverse()
    store_row, _ = normalize_record(record)
    assert [float(x[0]) for x in store_row["bids"]] == [100.0, 99.0]
    assert [float(x[0]) for x in store_row["asks"]] == [101.0, 102.0]
