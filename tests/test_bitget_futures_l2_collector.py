import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from scripts.android.collect_bitget_futures_l2 import capture_one, init_metadata


class FakeProvider:
    def __init__(self, timestamp):
        self.timestamp = timestamp

    def fetch_order_book(self, symbol, limit):
        return {
            "ts": str(int(self.timestamp.timestamp() * 1000)),
            "bids": [[100, 2], [99, 3]],
            "asks": [[101, 2], [102, 3]],
        }


def test_capture_persists_fresh_futures_l2_and_authorization(tmp_path):
    db_path = tmp_path / "research.sqlite"
    init_metadata(db_path)
    exchange_ts = datetime.now(UTC) - timedelta(seconds=1)
    from atlas.research.ohlcv_store import OHLCVDatasetStore
    result = capture_one(FakeProvider(exchange_ts), OHLCVDatasetStore(db_path),
                         db_path, "BTCUSDT", 2)
    assert result["execution_authorized"] is True
    assert result["source"] == "bitget_linear"
    with sqlite3.connect(db_path) as db:
        row = db.execute("""SELECT market_scope,execution_authorized,sequence_quality
            FROM futures_l2_snapshot_metadata""").fetchone()
    assert row[0] == "FUTURES_LINEAR_USDT_PERPETUAL"
    assert row[1] == 1
    assert "NOT_APPLICABLE" in row[2]


def test_capture_rejects_stale_or_future_dated_snapshot(tmp_path):
    db_path = tmp_path / "research.sqlite"
    init_metadata(db_path)
    from atlas.research.ohlcv_store import OHLCVDatasetStore
    stale = datetime.now(UTC) - timedelta(seconds=30)
    with pytest.raises(ValueError, match="freshness"):
        capture_one(FakeProvider(stale), OHLCVDatasetStore(db_path),
                    db_path, "BTCUSDT", 2, max_age_seconds=5)
    for offset in (timedelta(seconds=5), timedelta(milliseconds=100)):
        future = datetime.now(UTC) + offset
        with pytest.raises(ValueError, match="freshness"):
            capture_one(FakeProvider(future), OHLCVDatasetStore(db_path),
                        db_path, "BTCUSDT", 2, max_age_seconds=5)
