from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from scripts.android.collect_bitget_futures_replay_bars import collect_symbol


class FakeProvider:
    def __init__(self, rows):
        self.rows = rows

    def fetch_ohlcv(self, symbol, timeframe, limit):
        assert timeframe == "15m"
        return self.rows


def candle(ts):
    return SimpleNamespace(
        timestamp=ts, open=Decimal("100"), high=Decimal("102"),
        low=Decimal("99"), close=Decimal("101"), volume=Decimal("10"),
        symbol="BTCUSDT", timeframe="15m", source="bitget",
    )


def test_only_closed_futures_bars_are_persisted(tmp_path):
    now = datetime(2026, 12, 3, 12, 20, tzinfo=UTC)
    closed = candle(now - timedelta(minutes=20))
    forming = candle(now - timedelta(minutes=5))
    class Store:
        def __init__(self):
            self.saved = []
        def add_candles(self, rows):
            self.saved.extend(rows)
            return len(rows)
        def add_candles_resilient(self, rows):
            return self.add_candles(rows), []
    store = Store()
    result = collect_symbol(FakeProvider([closed, forming]), store, "BTCUSDT", timeframe="15m", now=now)
    assert result["fetched"] == 2
    assert result["closed"] == result["inserted"] == 1
    assert store.saved == [closed]


def test_collector_quarantines_revision_and_keeps_later_closed_bars(tmp_path):
    from decimal import Decimal
    from atlas.research.ohlcv_store import OHLCVDatasetStore

    now = datetime(2026, 12, 3, 12, 20, tzinfo=UTC)
    conflict_ts = now - timedelta(minutes=40)
    original = candle(conflict_ts)
    store = OHLCVDatasetStore(tmp_path / "collector-conflict.sqlite3")
    store.add_candles([original])
    revised = SimpleNamespace(
        timestamp=conflict_ts, open=Decimal("100"), high=Decimal("103"),
        low=Decimal("99"), close=Decimal("102"), volume=Decimal("12"),
        symbol="BTCUSDT", timeframe="15m", source="bitget",
    )
    later_a = candle(now - timedelta(minutes=35))
    later_b = candle(now - timedelta(minutes=20))

    result = collect_symbol(
        FakeProvider([revised, later_a, later_b]), store, "BTCUSDT",
        timeframe="15m", now=now,
    )

    assert result["inserted"] == 2
    assert result["conflict_count"] == 1
    assert result["conflict_timestamps"] == [conflict_ts.isoformat()]
    assert [row.timestamp for row in store.get_candles("BTCUSDT", "15m")] == [later_a.timestamp, later_b.timestamp]
