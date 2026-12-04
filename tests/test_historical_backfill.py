from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from scripts.android.backfill_bitget_futures_history import backfill_symbol


def candle(stamp):
    return SimpleNamespace(
        timestamp=stamp, open=Decimal("100"), high=Decimal("102"),
        low=Decimal("99"), close=Decimal("101"), volume=Decimal("10"),
        symbol="BTCUSDT", timeframe="1m", source="bitget",
    )


class Store:
    def __init__(self):
        self.rows = {}

    def add_candles(self, rows):
        added = 0
        for row in rows:
            key = row.timestamp
            if key not in self.rows:
                self.rows[key] = row
                added += 1
        return added

    def add_candles_resilient(self, rows):
        return self.add_candles(rows), []

    def quarantined_candle_timestamps(self, symbol, timeframe, source, timestamps):
        return set()


class PagedProvider:
    def __init__(self, rows, page_size=2):
        self.rows = sorted(rows, key=lambda row: row.timestamp)
        self.page_size = page_size
        self.cursors = []

    def fetch_ohlcv(self, symbol, timeframe, limit, *, end_time_ms, historical):
        assert historical is True
        assert timeframe == "1m"
        self.cursors.append(end_time_ms)
        eligible = [
            row for row in self.rows
            if int(row.timestamp.timestamp() * 1000) < end_time_ms
        ]
        return eligible[-min(limit, self.page_size):]


def test_backfill_pages_backward_and_persists_only_closed_window_rows():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    rows = [candle(now - timedelta(minutes=n)) for n in range(1, 7)]
    provider, store = PagedProvider(rows), Store()

    result = backfill_symbol(
        provider, store, "BTCUSDT", timeframe="1m", hours=1, now=now,
        page_size=2, page_pause=0,
    )

    assert result["pages"] == 4
    assert result["unique_closed_bars"] == 4
    assert result["inserted_bars"] == 4
    assert result["coverage_pct"] == 6.67
    assert result["gap_count"] == 0
    assert result["execution_authorized"] is False
    assert len(provider.cursors) == 4
    assert len(store.rows) == 4


def test_backfill_excludes_forming_and_out_of_window_bars():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    rows = [
        candle(now - timedelta(hours=2)),
        candle(now - timedelta(minutes=30)),
        candle(now - timedelta(seconds=30)),
    ]
    provider, store = PagedProvider(rows, page_size=10), Store()

    result = backfill_symbol(
        provider, store, "BTCUSDT", timeframe="1m", hours=1, now=now,
        page_size=10, page_pause=0,
    )

    assert result["unique_closed_bars"] == 1
    assert list(store.rows) == [now - timedelta(minutes=30)]


def test_backfill_fails_closed_when_cursor_does_not_progress():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    row = candle(now - timedelta(minutes=1))

    class StuckProvider:
        def fetch_ohlcv(self, *args, **kwargs):
            return [row]

    with pytest.raises(RuntimeError, match="no backward progress"):
        backfill_symbol(
            StuckProvider(), Store(), "BTCUSDT", timeframe="1m",
            hours=1, now=now, page_size=1, page_pause=0,
        )


def test_backfill_reports_max_page_limit_without_claiming_complete_window():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    rows = [candle(now - timedelta(minutes=n)) for n in range(1, 6)]
    result = backfill_symbol(
        PagedProvider(rows), Store(), "BTCUSDT", timeframe="1m",
        hours=1, now=now, page_size=2, page_pause=0, max_pages=1,
    )
    assert result["stop_reason"] == "MAX_PAGES_REACHED"
    assert result["coverage_pct"] < 100
