from datetime import UTC, datetime, timedelta

from atlas.research.execution_data_quality import summarize_order_book_coverage


def snapshot(timestamp, source="bitget"):
    return {
        "timestamp": timestamp, "source": source, "spread_bps": 1.0,
        "best_bid": 99.0, "best_ask": 101.0,
        "bid_size": 1.0, "ask_size": 1.0, "mid_price": 100.0,
    }


def test_forward_book_coverage_eligible_only_when_all_gates_pass():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [snapshot(start + timedelta(seconds=30 * i)) for i in range(24 * 120 + 1)]
    report = summarize_order_book_coverage(
        rows, symbol="BTCUSDT", expected_interval_seconds=30,
        min_hours=1, min_density=0.99, max_gap_seconds=60,
        now=rows[-1]["timestamp"],
    )
    assert report["eligible_for_spread_oos"] is True
    assert report["snapshot_count"] == 2881
    assert report["observation_density"] == 1.0


def test_orderbook_quality_rejects_stale_gap_and_mixed_sources():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [snapshot(start), snapshot(start + timedelta(hours=2), "other")]
    report = summarize_order_book_coverage(
        rows, symbol="ETHUSDT", min_hours=1, min_density=0.5,
        max_gap_seconds=600, now=start + timedelta(hours=2, minutes=10),
    )
    assert report["eligible_for_spread_oos"] is False
    assert "excessive_collection_gap" in report["reasons_not_eligible"]
    assert "unexpected_or_mixed_source" in report["reasons_not_eligible"]
    assert "collector_stale_or_stopped" in report["reasons_not_eligible"]


def test_empty_orderbook_history_is_not_eligible():
    report = summarize_order_book_coverage(
        [], symbol="DOGEUSDT", now=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert report["eligible_for_spread_oos"] is False
    assert report["snapshot_count"] == 0


def test_quality_report_can_scope_to_current_forward_collection_epoch(tmp_path):
    from atlas.research.execution_data_quality import build_execution_data_quality_report

    class Store:
        def get_order_book_snapshots(self, symbol, *, start=None, end=None, source=None):
            all_rows = [
                snapshot(datetime(2025, 12, 31, tzinfo=UTC)),
                snapshot(datetime(2026, 1, 1, tzinfo=UTC)),
                snapshot(datetime(2026, 1, 1, 0, 0, 30, tzinfo=UTC)),
            ]
            return [row for row in all_rows if (start is None or row["timestamp"] >= start) and (source is None or row["source"] == source)]

    start = datetime(2026, 1, 1, tzinfo=UTC)
    report = build_execution_data_quality_report(
        Store(), ["BTCUSDT"], start=start, now=start + timedelta(seconds=30),
        min_hours=0, min_density=0.9, max_gap_seconds=60,
    )
    row = report["symbols"][0]
    assert row["snapshot_count"] == 2
    assert row["max_gap_seconds"] == 30
    assert report["collection_window_start"] == start.isoformat()


def test_coverage_can_validate_each_venue_without_mixing_provenance():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [snapshot(start + timedelta(seconds=30 * i), "bybit") for i in range(121)]
    report = summarize_order_book_coverage(
        rows, symbol="BTCUSDT", expected_interval_seconds=30,
        min_hours=1, min_density=0.99, max_gap_seconds=60,
        now=rows[-1]["timestamp"], expected_source="bybit",
    )
    assert report["eligible_for_spread_oos"] is True
    assert report["expected_source"] == "bybit"


def test_coverage_rejects_mixed_venues_even_when_expected_source_is_present():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [snapshot(start, "bybit"), snapshot(start + timedelta(seconds=30), "bitget")]
    report = summarize_order_book_coverage(
        rows, symbol="BTCUSDT", min_hours=0, min_density=0.5,
        max_gap_seconds=60, now=rows[-1]["timestamp"], expected_source="bybit",
    )
    assert report["eligible_for_spread_oos"] is False
    assert "unexpected_or_mixed_source" in report["reasons_not_eligible"]


def test_execution_quality_report_propagates_expected_venue():
    from atlas.research.execution_data_quality import build_execution_data_quality_report

    class Store:
        def get_order_book_snapshots(self, symbol, *, start=None, end=None, source=None):
            base = datetime(2026, 1, 1, tzinfo=UTC)
            rows = [snapshot(base + timedelta(seconds=30 * i), "bybit") for i in range(121)]
            return [row for row in rows if (start is None or row["timestamp"] >= start) and (source is None or row["source"] == source)]

    start = datetime(2026, 1, 1, tzinfo=UTC)
    report = build_execution_data_quality_report(
        Store(), ["BTCUSDT"], start=start, now=start + timedelta(hours=1),
        min_hours=1, min_density=0.99, max_gap_seconds=60,
        expected_source="bybit",
    )
    assert report["status"] == "eligible"
    assert report["policy"]["source"] == "bybit"
    assert report["symbols"][0]["expected_source"] == "bybit"


def test_store_orderbook_query_can_filter_source_without_mixing(tmp_path):
    from atlas.research.ohlcv_store import OHLCVDatasetStore

    store = OHLCVDatasetStore(tmp_path / "books.sqlite")
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    for source in ("bitget", "bitget_linear", "ramzinex_spot"):
        store.add_order_book_snapshot({
            "symbol": "BTCUSDT", "timestamp": stamp,
            "best_bid": 99.0, "best_ask": 101.0,
            "bid_size": 1.0, "ask_size": 1.0,
            "mid_price": 100.0, "spread_bps": 200.0, "source": source,
        })
    rows = store.get_order_book_snapshots("BTCUSDT", source="bitget_linear")
    assert len(rows) == 1
    assert rows[0]["source"] == "bitget_linear"
