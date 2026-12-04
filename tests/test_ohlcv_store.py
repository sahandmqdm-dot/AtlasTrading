from datetime import UTC,datetime,timedelta
from decimal import Decimal
import pytest
from atlas.market_data.base import OHLCV
from atlas.research.ohlcv_store import OHLCVDatasetStore,DatasetConflictError

def bar(i=0, close='10', source='bybit'):
    t=datetime(2026,1,1,tzinfo=UTC)+timedelta(minutes=i*15)
    c=Decimal(close)
    return OHLCV(t,c,c+Decimal('1'),c-Decimal('1'),c,Decimal('100'), 'BTCUSDT','15m',source)

def test_store_idempotent_and_ordered(tmp_path):
    store=OHLCVDatasetStore(tmp_path/'dataset.sqlite')
    assert store.add_candles([bar(2),bar(0),bar(1)])==3
    assert store.add_candles([bar(0),bar(1)])==0
    data=store.get_candles('btcusdt','15m')
    assert [x.timestamp for x in data]==sorted(x.timestamp for x in data)
    assert store.manifest('BTCUSDT','15m')['count']==3
    assert len(store.get_candles('BTCUSDT','15m',limit=2))==2

def test_conflicting_duplicate_rejected(tmp_path):
    store=OHLCVDatasetStore(tmp_path/'data.db')
    store.add_candles([bar(0)])
    with pytest.raises(DatasetConflictError):store.add_candles([bar(0,'11')])
    with pytest.raises(DatasetConflictError):store.add_candles([bar(1),bar(1,'11')])

def test_invalid_ohlcv_rejected(tmp_path):
    store=OHLCVDatasetStore(tmp_path/'data.db')
    b=bar(0)
    bad=OHLCV(b.timestamp,b.open,b.low,b.high,b.close,b.volume,b.symbol,b.timeframe,b.source)
    with pytest.raises(ValueError,match='Inconsistent'):
        store.add_candles([bad])

def test_limit_validation(tmp_path):
    store=OHLCVDatasetStore(tmp_path/'data.db')
    for value in (0,-1,True,1.5):
        with pytest.raises(ValueError):store.get_candles('BTCUSDT','15m',limit=value)


def test_funding_store_is_idempotent_and_rejects_conflicts(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "funding.sqlite")
    row = {"symbol": "BTCUSDT", "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
           "funding_rate": 0.0001, "source": "bitget"}
    assert store.add_funding_rates([row]) == 1
    assert store.add_funding_rates([row]) == 0
    assert store.get_funding_rates("BTCUSDT") == {"2026-01-01T00:00:00+00:00": 0.0001}
    assert store.funding_manifest("BTCUSDT")["count"] == 1
    with pytest.raises(DatasetConflictError):
        store.add_funding_rates([{**row, "funding_rate": 0.0002}])


def test_funding_store_separates_venues_at_same_settlement_time(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "multi_venue_funding.sqlite")
    ts = datetime(2026, 1, 1, tzinfo=UTC)
    bitget = {"symbol": "BTCUSDT", "timestamp": ts, "funding_rate": 0.0001, "source": "bitget"}
    bybit = {"symbol": "BTCUSDT", "timestamp": ts, "funding_rate": -0.0002, "source": "bybit"}
    assert store.add_funding_rates([bitget, bybit]) == 2
    assert store.add_funding_rates([bitget, bybit]) == 0
    assert store.get_funding_rates("BTCUSDT", source="bitget") == {
        "2026-01-01T00:00:00+00:00": 0.0001
    }
    assert store.get_funding_rates("BTCUSDT", source="bybit") == {
        "2026-01-01T00:00:00+00:00": -0.0002
    }
    with pytest.raises(ValueError, match="multiple venues"):
        store.get_funding_rates("BTCUSDT")
    with pytest.raises(DatasetConflictError):
        store.add_funding_rates([{**bybit, "funding_rate": 0.0003}])


def test_funding_reobservation_updates_receive_heartbeat_without_conflict(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "funding_heartbeat.sqlite")
    settlement = datetime(2026, 1, 1, tzinfo=UTC)
    first = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
    later = datetime(2026, 1, 1, 0, 2, tzinfo=UTC)
    row = {"symbol": "BTCUSDT", "timestamp": settlement,
           "funding_rate": 0.0001, "source": "bitget", "receive_ts": first}
    assert store.add_funding_rates([row]) == 1
    assert store.add_funding_rates([{**row, "receive_ts": later}]) == 0
    import sqlite3
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT receive_ts FROM funding_settlements").fetchone()[0] == later.isoformat()


def test_funding_store_migrates_legacy_rows_non_destructively(tmp_path):
    import sqlite3
    path = tmp_path / "legacy_funding.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE funding_rates(
            symbol TEXT NOT NULL, timestamp TEXT NOT NULL, funding_rate TEXT NOT NULL,
            source TEXT NOT NULL, PRIMARY KEY(symbol,timestamp))""")
        db.execute("INSERT INTO funding_rates VALUES(?,?,?,?)", (
            "BTCUSDT", "2026-01-01T00:00:00+00:00", "0.0001", "bitget"
        ))
    store = OHLCVDatasetStore(path)
    assert store.get_funding_rates("BTCUSDT", source="bitget") == {
        "2026-01-01T00:00:00+00:00": 0.0001
    }
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM funding_rates").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM funding_settlements").fetchone()[0] == 1


def test_funding_store_rejects_naive_timestamp_and_nonfinite_rate(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "funding.sqlite")
    row = {"symbol": "BTCUSDT", "timestamp": datetime(2026, 1, 1),
           "funding_rate": 0.0001, "source": "bitget"}
    with pytest.raises(ValueError, match="timezone-aware"):
        store.add_funding_rates([row])
    row["timestamp"] = datetime(2026, 1, 1, tzinfo=UTC)
    row["funding_rate"] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        store.add_funding_rates([row])


def test_order_book_snapshot_store_validates_and_deduplicates(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "books.sqlite")
    row = {"symbol": "BTCUSDT", "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
           "best_bid": 99.0, "best_ask": 101.0, "bid_size": 2.0, "ask_size": 3.0,
           "mid_price": 100.0, "spread_bps": 200.0, "source": "bitget"}
    assert store.add_order_book_snapshot(row) is True
    assert store.add_order_book_snapshot(row) is False
    rows = store.get_order_book_snapshots("BTCUSDT")
    assert len(rows) == 1 and rows[0]["spread_bps"] == pytest.approx(200)
    with pytest.raises(ValueError, match="bid must be below ask"):
        store.add_order_book_snapshot({**row, "best_bid": 102.0})


def test_l2_store_preserves_levels_and_is_idempotent(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "l2.sqlite")
    row = {"symbol": "BTCUSDT", "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
           "source": "bitget_archive", "bids": [[99, 2], [98, 3]],
           "asks": [[101, 4], [102, 5]]}
    assert store.add_order_book_levels(row) is True
    assert store.add_order_book_levels(row) is False
    levels = store.get_order_book_levels("BTCUSDT", source="bitget_archive")
    assert len(levels) == 1
    assert levels[0]["bids"] == [[99.0, 2.0], [98.0, 3.0]]
    assert levels[0]["asks"] == [[101.0, 4.0], [102.0, 5.0]]
    with pytest.raises(DatasetConflictError):
        store.add_order_book_levels({**row, "bids": [[99, 7], [98, 3]]})


def test_l2_store_rejects_bad_ordering_and_crossed_books(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "l2.sqlite")
    row = {"symbol": "BTCUSDT", "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
           "source": "okx_archive", "bids": [[99, 2], [100, 3]],
           "asks": [[101, 4], [102, 5]]}
    with pytest.raises(ValueError, match="descending"):
        store.add_order_book_levels(row)
    row["bids"] = [[102, 2], [100, 3]]
    with pytest.raises(ValueError, match="below best ask"):
        store.add_order_book_levels(row)


def test_orderbook_archive_csv_normalization_and_timezone(tmp_path):
    from scripts.android.import_orderbook_archive import iter_snapshots
    source = tmp_path / "depth.csv"
    source.write_text(
        "timestamp,symbol,side,price,quantity\n"
        "1796200000000,BTCUSDT,bid,99,2\n"
        "1796200000000,BTCUSDT,bid,98,3\n"
        "1796200000000,BTCUSDT,ask,101,4\n"
        "1796200000000,BTCUSDT,ask,102,5\n", encoding="utf-8"
    )
    rows = list(iter_snapshots(source, "bitget_archive"))
    assert len(rows) == 1
    assert rows[0]["bids"] == [[Decimal("99"), Decimal("2")], [Decimal("98"), Decimal("3")]]
    assert rows[0]["timestamp"].tzinfo == UTC


def test_orderbook_archive_rejects_unsorted_rows(tmp_path):
    from scripts.android.import_orderbook_archive import iter_snapshots
    source = tmp_path / "bad.csv"
    source.write_text(
        "timestamp,symbol,side,price,quantity\n"
        "1796200000000,ETHUSDT,bid,99,2\n"
        "1796200000000,BTCUSDT,bid,98,3\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="sorted"):
        list(iter_snapshots(source, "okx_archive"))


def test_l2_snapshot_atomically_writes_levels_and_top_projection(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "atomic-l2.sqlite")
    row = {"symbol": "BTCUSDT", "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
           "source": "bitget_archive", "bids": [[99, 2], [98, 3]],
           "asks": [[101, 4], [102, 5]]}
    assert store.add_order_book_l2_snapshot(row) is True
    assert store.add_order_book_l2_snapshot(row) is False
    assert len(store.get_order_book_levels("BTCUSDT")) == 1
    top = store.get_order_book_snapshots("BTCUSDT")
    assert len(top) == 1 and top[0]["best_bid"] == 99.0 and top[0]["best_ask"] == 101.0


def test_l2_snapshot_conflicting_projection_does_not_partially_write(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "atomic-l2.sqlite")
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    store.add_order_book_snapshot({"symbol": "BTCUSDT", "timestamp": stamp, "source": "bitget_archive",
        "best_bid": 99, "best_ask": 101, "bid_size": 2, "ask_size": 4,
        "mid_price": 100, "spread_bps": 200})
    row = {"symbol": "BTCUSDT", "timestamp": stamp, "source": "bitget_archive",
           "bids": [[98, 2]], "asks": [[101, 4]]}
    with pytest.raises(DatasetConflictError):
        store.add_order_book_l2_snapshot(row)
    assert store.get_order_book_levels("BTCUSDT") == []


def test_strict_l2_query_requires_authorized_futures_provenance(tmp_path):
    import sqlite3
    store = OHLCVDatasetStore(tmp_path / "authorized-l2.sqlite")
    ts = datetime(2026, 1, 1, tzinfo=UTC)
    for source in ("bitget_linear", "ramzinex_spot"):
        store.add_order_book_l2_snapshot({
            "symbol": "BTCUSDT", "timestamp": ts, "source": source,
            "bids": [[99, 2], [98, 3]], "asks": [[101, 2], [102, 3]],
        })
    with sqlite3.connect(store.path) as db:
        for source, scope, authorized in (
            ("bitget_linear", "FUTURES_LINEAR_USDT_PERPETUAL", 1),
            ("ramzinex_spot", "SPOT_SHADOW_ONLY_NOT_FUTURES_EXECUTION_EVIDENCE", 0),
        ):
            db.execute("""INSERT INTO futures_l2_snapshot_metadata
                (symbol,exchange_ts,receive_ts,source,processing_ts,snapshot_mode,
                 sequence_quality,exchange_age_seconds,market_scope,execution_authorized)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", (
                    "BTCUSDT", ts.isoformat(), ts.isoformat(), source, ts.isoformat(),
                    "ATOMIC_REST_FULL_SNAPSHOT", "TEST", 0.1, scope, authorized,
                ))
    eligible = store.get_order_book_levels(
        "BTCUSDT", require_execution_authorized=True
    )
    assert len(eligible) == 1
    assert eligible[0]["source"] == "bitget_linear"
    assert store.get_order_book_levels("BTCUSDT", source="ramzinex_spot",
                                       require_execution_authorized=True) == []



def test_strict_l2_query_without_metadata_table_fails_closed_to_empty(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "no-futures-metadata.sqlite")
    store.add_order_book_l2_snapshot({
        "symbol": "BTCUSDT", "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
        "source": "bitget_linear", "bids": [[99, 2]], "asks": [[101, 2]],
    })
    assert store.get_order_book_levels(
        "BTCUSDT", require_execution_authorized=True
    ) == []


def test_resilient_candle_batch_quarantines_revision_and_keeps_good_rows(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "candle-conflicts.sqlite")
    original = bar(0, "10")
    revised = bar(0, "11")
    store.add_candles([original])

    inserted, conflicts = store.add_candles_resilient([bar(1), revised, bar(2)])

    assert inserted == 2
    assert conflicts == [original.timestamp.isoformat()]
    # The original is preserved for audit, but quarantined rows are excluded from research reads.
    assert [row.timestamp for row in store.get_candles("BTCUSDT", "15m")] == [bar(1).timestamp, bar(2).timestamp]
    assert len(store.get_candles("BTCUSDT", "15m", limit=10)) == 2
    assert store.quarantined_candle_timestamps("BTCUSDT", "15m", "bybit", [original.timestamp]) == {original.timestamp.isoformat()}

    inserted_again, conflicts_again = store.add_candles_resilient([revised, bar(3)])
    assert inserted_again == 1
    assert conflicts_again == []  # previously quarantined timestamps are skipped without repeated alerts
    import sqlite3
    with sqlite3.connect(store.path) as db:
        row = db.execute("SELECT occurrences FROM candle_conflicts").fetchone()
        assert row[0] == 1
        preserved = db.execute("SELECT close FROM candles WHERE symbol='BTCUSDT' AND timestamp=?", (original.timestamp.isoformat(),)).fetchone()
        assert preserved[0] == "10"
