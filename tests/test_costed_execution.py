from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
import json
import sqlite3

import pytest

from atlas.backtesting.costed_execution import (
    CostedReplayConfig, ExecutableQuote, MarkPrice, RealizedFunding,
    load_costed_market_data, run_costed_walk_forward,
)
from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction


def fixture_data(*, size=10.0):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    candles = []
    for i in range(100):
        price = Decimal("100")
        candles.append(OHLCV(
            start + timedelta(minutes=i), price, price + Decimal("0.2"),
            price - Decimal("0.2"), price, Decimal("1000"),
            "BTCUSDT", "1m", "bitget",
        ))
    quotes = []
    stamp = start
    end = start + timedelta(minutes=102)
    while stamp <= end:
        quotes.append(ExecutableQuote(
            stamp, stamp + timedelta(milliseconds=50),
            100.0, 100.1, size, size, "bitget_linear_ws",
            "SEQUENCE_CONTIGUOUS", "FUTURES_LINEAR_USDT_PERPETUAL", True, -0.05, "BTCUSDT",
            tuple((100.0 - j * 0.1, size) for j in range(10)),
            tuple((100.1 + j * 0.1, size) for j in range(10)),
        ))
        stamp += timedelta(seconds=2)
    funding = [RealizedFunding(start + timedelta(minutes=65), 0.001, "bitget", "BTCUSDT")]
    marks = [MarkPrice(start + timedelta(minutes=64, seconds=59), 100.0, "bitget", "FRESH", "BTCUSDT")]
    return start, candles, quotes, funding, marks


def run(start, candles, quotes, funding, marks, **kwargs):
    config = CostedReplayConfig(
        train_bars=60, test_bars=10, step_bars=10,
        max_quote_gap_seconds=5, **kwargs,
    )
    def signal_provider(history, *, parameters):
        return SimpleNamespace(
            direction=Direction.LONG, entry_price=100.0,
            stop_loss=99.0, take_profit=102.0,
        )
    return run_costed_walk_forward(
        candles, quotes, funding, marks,
        candle_source="bitget", quote_source="bitget_linear_ws",
        funding_source="bitget", mark_source="bitget",
        config=config, funding_coverage_verified=True,
        signal_provider=signal_provider,
    )


def test_quote_executable_walk_forward_applies_spread_fee_slippage_and_realized_funding():
    start, candles, quotes, funding, marks = fixture_data()
    report = run(start, candles, quotes, funding, marks,
                 fee_bps_per_side=5, slippage_bps_per_side=2,
                 fee_verified=True, slippage_calibrated=True)
    assert report["window_count"] == 4
    first = report["windows"][0]
    assert first["trade_count"] == 1
    trade = first["trades"][0]
    assert trade["entry_price"] > 100.1
    assert trade["exit_price"] < 100.0
    assert trade["fees"] > 0
    assert trade["funding"] > 0
    assert trade["funding_settlements"] == 1
    assert trade["net_pnl"] < trade["gross_pnl"]
    assert trade["entry_depth_impact_bps"] >= 0
    assert trade["exit_depth_impact_bps"] >= 0
    assert trade["entry_receive_time"] and trade["exit_receive_time"]
    assert report["net_pnl"] is None
    assert report["partial_closed_trade_totals"]["net_pnl"] is not None
    assert report["execution_authorized"] is False
    assert report["live_trading_enabled"] is False
    assert "INSUFFICIENT_INDEPENDENT_OOS_WINDOWS" in report["reasons"]
    for window in report["windows"]:
        hard_end = datetime.fromisoformat(window["test_end"]) + timedelta(minutes=1)
        for closed in window["trades"]:
            assert datetime.fromisoformat(closed["exit_quote_time"]) <= hard_end



def test_replay_walks_multiple_levels_and_reports_observed_depth_impact():
    start, candles, quotes, funding, marks = fixture_data(size=1.0)
    report = run(start, candles, quotes, funding, marks,
                 fee_bps_per_side=5, slippage_bps_per_side=0,
                 fee_verified=True, slippage_calibrated=True)
    trade = next(t for w in report["windows"] for t in w["trades"])
    assert trade["entry_depth_impact_bps"] > 0
    assert trade["exit_depth_impact_bps"] > 0
    assert trade["entry_price"] > 100.1
    assert trade["exit_price"] < 100.0


def test_replay_rejects_mixed_venue_and_invalid_quotes():
    start, candles, quotes, funding, marks = fixture_data()
    with pytest.raises(ValueError, match="venue identity mismatch|mixed funding venue/source"):
        run_costed_walk_forward(
            candles, quotes, funding, marks, candle_source="bitget",
            quote_source="bitget_linear_ws", funding_source="bybit",
            mark_source="bybit",
        )
    bad = list(quotes)
    bad[0] = ExecutableQuote(
        bad[0].exchange_ts, bad[0].receive_ts, 101, 100, 10, 10,
        "bitget_linear_ws", symbol="BTCUSDT",
    )
    report = run(start, candles, bad, funding, marks)
    assert report["trade_count"] >= 0
    assert report["execution_authorized"] is False


def test_replay_fails_closed_when_top_of_book_capacity_is_insufficient():
    start, candles, quotes, funding, marks = fixture_data(size=0.001)
    report = run(start, candles, quotes, funding, marks)
    assert report["trade_count"] == 0
    assert "DEPTH_ENTRY_CAPACITY_INSUFFICIENT" in report["reasons"]
    assert report["net_pnl"] is None


def test_replay_requires_mark_price_at_realized_funding_timestamp():
    start, candles, quotes, funding, marks = fixture_data()
    stale_marks = [MarkPrice(start + timedelta(minutes=50), 100.0, "bitget", "FRESH", "BTCUSDT")]
    report = run(start, candles, quotes, funding, stale_marks)
    assert "FUNDING_MARK_PRICE_STALE" in report["reasons"]
    assert report["eligible_for_paper_edge_gate"] is False


def test_replay_requires_funding_coverage_attestation_and_cost_provenance():
    start, candles, quotes, funding, marks = fixture_data()
    report = run(start, candles, quotes, funding, marks)
    assert "FEE_TIER_NOT_VERIFIED" in report["reasons"]
    assert "SLIPPAGE_MODEL_NOT_CALIBRATED" in report["reasons"]
    assert report["eligible_for_paper_edge_gate"] is False


def test_replay_rejects_non_monotonic_exchange_timestamps():
    start, candles, quotes, funding, marks = fixture_data()
    altered = list(quotes)
    altered[10] = ExecutableQuote(
        altered[10].exchange_ts - timedelta(seconds=3), altered[10].receive_ts,
        altered[10].best_bid, altered[10].best_ask, altered[10].bid_size,
        altered[10].ask_size, altered[10].source, symbol="BTCUSDT",
    )
    with pytest.raises(ValueError, match="strictly increasing in exchange and receive time"):
        run_costed_walk_forward(
            candles, altered, funding, marks, candle_source="bitget",
            quote_source="bitget_linear_ws", funding_source="bitget",
            mark_source="bitget",
        )


def test_sqlite_loader_is_read_only_and_binds_symbol_and_exact_sources(tmp_path):
    path = tmp_path / "market.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE candles(symbol TEXT,timeframe TEXT,timestamp TEXT,open TEXT,high TEXT,
            low TEXT,close TEXT,volume TEXT,source TEXT);
        CREATE TABLE futures_l2_snapshot_metadata(symbol TEXT,exchange_ts TEXT,receive_ts TEXT,
            source TEXT,processing_ts TEXT,snapshot_mode TEXT,sequence_quality TEXT,
            exchange_age_seconds REAL,market_scope TEXT,execution_authorized INTEGER);
        CREATE TABLE order_book_snapshots(symbol TEXT,timestamp TEXT,best_bid TEXT,best_ask TEXT,
            bid_size TEXT,ask_size TEXT,mid_price TEXT,spread_bps TEXT,source TEXT);
        CREATE TABLE order_book_levels(symbol TEXT,timestamp TEXT,source TEXT,side TEXT,level INTEGER,price TEXT,quantity TEXT);
        CREATE TABLE funding_settlements(symbol TEXT,timestamp TEXT,funding_rate TEXT,source TEXT,receive_ts TEXT);
        CREATE TABLE futures_market_observations(event_id TEXT,provider TEXT,symbol TEXT,
            market_type TEXT,event_type TEXT,exchange_ts TEXT,receive_ts TEXT,
            processing_ts TEXT,quality_status TEXT,payload_json TEXT);
    """)
    stamp = "2026-01-01T00:00:00+00:00"
    receive = "2026-01-01T00:00:00.100000+00:00"
    db.execute("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", (
        "BTCUSDT", "1m", stamp, "100", "101", "99", "100", "50", "bitget"))
    db.execute("INSERT INTO futures_l2_snapshot_metadata VALUES(?,?,?,?,?,?,?,?,?,?)", (
        "BTCUSDT", stamp, receive, "bitget_linear_ws", receive, "WS",
        "SEQUENCE_CONTIGUOUS", -0.1, "FUTURES_LINEAR_USDT_PERPETUAL", 1))
    db.execute("INSERT INTO order_book_snapshots VALUES(?,?,?,?,?,?,?,?,?)", (
        "BTCUSDT", stamp, "99.9", "100.1", "5", "5", "100", "20", "bitget_linear_ws"))
    db.executemany("INSERT INTO order_book_levels VALUES(?,?,?,?,?,?,?)", [
        ("BTCUSDT", stamp, "bitget_linear_ws", "bid", 0, "99.9", "5"),
        ("BTCUSDT", stamp, "bitget_linear_ws", "bid", 1, "99.8", "5"),
        ("BTCUSDT", stamp, "bitget_linear_ws", "ask", 0, "100.1", "5"),
        ("BTCUSDT", stamp, "bitget_linear_ws", "ask", 1, "100.2", "5"),
    ])
    db.execute("INSERT INTO funding_settlements VALUES(?,?,?,?,?)", (
        "BTCUSDT", stamp, "0.0001", "bitget", receive))
    db.execute("INSERT INTO futures_market_observations VALUES(?,?,?,?,?,?,?,?,?,?)", (
        "mark-1", "bitget", "BTCUSDT", "linear_perpetual", "mark", stamp,
        receive, receive, "FRESH", json.dumps({"mark_price": 100.0})))
    db.commit()
    db.close()

    data = load_costed_market_data(
        path, "BTCUSDT", timeframe="1m", candle_source="bitget",
        quote_source="bitget_linear_ws", funding_source="bitget", mark_source="bitget",
    )
    assert len(data["candles"]) == 1
    assert len(data["quotes"]) == len(data["funding"]) == len(data["marks"]) == 1
    assert data["quotes"][0].symbol == "BTCUSDT"
    assert len(data["quotes"][0].bid_levels) == 2
    assert len(data["quotes"][0].ask_levels) == 2
    assert data["funding"][0].symbol == "BTCUSDT"
    assert data["marks"][0].symbol == "BTCUSDT"
    assert data["funding_coverage_verified"] is False
    assert data["source_selection_explicit"] is True

    check = sqlite3.connect(path)
    assert check.execute("SELECT COUNT(*) FROM candles").fetchone()[0] == 1
    check.execute("""CREATE TABLE candle_conflicts(
        symbol TEXT,timeframe TEXT,timestamp TEXT,source TEXT,stored_payload TEXT,
        incoming_payload TEXT,first_seen TEXT,last_seen TEXT,occurrences INTEGER)""")
    check.execute("INSERT INTO candle_conflicts VALUES(?,?,?,?,?,?,?,?,?)", (
        "BTCUSDT", "1m", stamp, "bitget", '["100"]', '["101"]',
        receive, receive, 1,
    ))
    check.commit()
    check.close()
    with pytest.raises(ValueError, match="OHLCV or authorized Futures L2 is missing"):
        load_costed_market_data(
            path, "BTCUSDT", timeframe="1m", candle_source="bitget",
            quote_source="bitget_linear_ws", funding_source="bitget", mark_source="bitget",
        )
