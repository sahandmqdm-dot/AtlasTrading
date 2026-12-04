from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.market_data.base import OHLCV
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.research.strategy_readiness import build_strategy_readiness_report


def _rows(symbol="BTCUSDT", source="bitget", count=80):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    rows = []
    for i in range(count):
        price = Decimal("100") + Decimal(i) / Decimal("10")
        rows.append(OHLCV(
            start + timedelta(minutes=15 * i), price, price + 1, price - 1,
            price, Decimal("100"), symbol, "15m", source,
        ))
    return rows


def test_readiness_report_is_research_only_and_source_specific(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "research.sqlite")
    rows = _rows()
    store.add_candles(rows)
    now = rows[-1].timestamp + timedelta(minutes=15)
    report = build_strategy_readiness_report(
        store, now=now, symbols=("BTCUSDT", "ETHUSDT"), timeframes=("15m",)
    )
    assert report["candidate_count"] == 2
    assert report["ready_count"] == 1
    assert report["execution_authorized"] is False
    assert report["dispatch_enabled"] is False
    assert report["candidates"][0]["status"] == "READY_RESEARCH_ONLY"
    assert report["candidates"][0]["source"] == "bitget"
    assert report["candidates"][1]["status"] == "NO_DATA"


def test_mixed_venue_rows_are_never_combined(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "mixed.sqlite")
    rows = _rows(count=80)
    store.add_candles(rows[:40])
    store.add_candles(_rows(source="bybit", count=80)[40:])
    now = rows[-1].timestamp + timedelta(minutes=15)
    report = build_strategy_readiness_report(
        store, now=now, symbols=("BTCUSDT",), timeframes=("15m",)
    )
    assert report["candidate_count"] == 2
    assert report["ready_count"] == 0
    assert {x["source"] for x in report["candidates"]} == {"bitget", "bybit"}
    assert all(x["status"] == "BLOCKED" for x in report["candidates"])


def test_stale_data_is_blocked_in_readiness_report(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "stale.sqlite")
    rows = _rows()
    store.add_candles(rows)
    now = rows[-1].timestamp + timedelta(minutes=15, hours=2)
    report = build_strategy_readiness_report(
        store, now=now, symbols=("BTCUSDT",), timeframes=("15m",)
    )
    assert report["ready_count"] == 0
    assert report["candidates"][0]["status"] == "BLOCKED"
    assert "stale" in report["candidates"][0]["reason"]
