from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.research.ict_vwap_rsi_backtest import compare_ict_vwap_rsi
from atlas.research.ict_vwap_rsi import evaluate_ict_vwap_rsi, evaluate_ict_vwap_rsi_series


def _candles(count=80):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    price = 100.0
    for i in range(count):
        close = price + (0.25 if i % 3 else -0.15)
        high, low = max(price, close) + 0.4, min(price, close) - 0.4
        rows.append(OHLCV(start + timedelta(minutes=15 * i), Decimal(str(price)),
                          Decimal(str(high)), Decimal(str(low)), Decimal(str(close)),
                          Decimal("10"), "BTCUSDT", "15m", "bitget"))
        price = close
    return rows


def test_ict_vwap_rsi_comparison_has_matched_variants_and_no_future_entry():
    result = compare_ict_vwap_rsi(_candles())
    assert result["status"] == "RESEARCH_ONLY"
    assert set(result["variants"]) == {"A", "B", "C"}
    assert result["execution"]["signal_uses_future_bars"] is False
    assert result["execution"]["funding_sign_convention"] == "positive_rate_debits_longs_credits_shorts"
    assert result["variants"]["A"]["trade_count"] >= result["variants"]["B"]["trade_count"]
    assert result["variants"]["B"]["trade_count"] >= result["variants"]["C"]["trade_count"]
    for variant in result["variants"].values():
        assert all(t["entry_index"] > 0 for t in variant["trades"])


def test_ict_vwap_rsi_comparison_rejects_mixed_provider_data():
    rows = _candles()
    rows[-1] = OHLCV(rows[-1].timestamp, rows[-1].open, rows[-1].high,
                     rows[-1].low, rows[-1].close, rows[-1].volume,
                     "BTCUSDT", "15m", "other")
    with pytest.raises(ValueError, match="mixed symbol"):
        compare_ict_vwap_rsi(rows)


def test_ict_vwap_rsi_comparison_rejects_negative_costs():
    with pytest.raises(ValueError, match="cost assumptions"):
        compare_ict_vwap_rsi(_candles(), fee_bps=-1)


def test_streaming_detector_matches_prefix_detector():
    rows = _candles(120)
    streaming = evaluate_ict_vwap_rsi_series(rows, start_index=60)
    for prefix_len in (60, 75, 100, 120):
        expected = evaluate_ict_vwap_rsi(rows[:prefix_len])
        actual = streaming[prefix_len]
        assert actual.side == expected.side
        assert actual.sweep == expected.sweep
        assert actual.market_structure_shift == expected.market_structure_shift
        assert actual.fair_value_gap == expected.fair_value_gap
        assert actual.vwap_position == expected.vwap_position
        assert actual.rsi == pytest.approx(expected.rsi) if expected.rsi is not None else actual.rsi is None
        assert actual.vwap == pytest.approx(expected.vwap) if expected.vwap is not None else actual.vwap is None


def test_realized_funding_cost_is_directional_and_signed():
    from atlas.research.ict_vwap_rsi_backtest import _realized_funding_cost_r
    entry_time = datetime(2026, 1, 1, tzinfo=UTC)
    settlement = datetime(2026, 1, 1, 8, tzinfo=UTC)
    exit_time = datetime(2026, 1, 1, 16, tzinfo=UTC)
    events = [(settlement, 0.001), (exit_time, -0.0005)]
    long_cost = _realized_funding_cost_r("LONG", 100.0, 2.0, entry_time, exit_time, events)
    short_cost = _realized_funding_cost_r("SHORT", 100.0, 2.0, entry_time, exit_time, events)
    assert long_cost == pytest.approx(0.025)
    assert short_cost == pytest.approx(-0.025)


def test_realized_funding_mode_is_explicit_and_does_not_apply_estimate():
    rows = _candles(100)
    rates = {"2026-01-01T08:00:00+00:00": 0.0001}
    result = compare_ict_vwap_rsi(rows, funding_rate_by_timestamp=rates)
    assert result["execution"]["funding_model"] == "realized_exchange_settlements"
    assert result["execution"]["funding_events_available"] == 1
    assert result["execution"]["estimated_funding_bps_per_8h"] is None
    for variant in result["variants"].values():
        for trade in variant["trades"]:
            assert "funding_cost_r" in trade
            assert "funding_event_count" in trade


def test_timestamped_spread_cost_is_added_and_stale_snapshots_fail_closed():
    rows = _candles(100)
    snapshots = [{"timestamp": row.timestamp, "spread_bps": 2.0} for row in rows]
    baseline = compare_ict_vwap_rsi(rows)
    spread_aware = compare_ict_vwap_rsi(rows, spread_snapshots=snapshots)
    assert spread_aware["execution"]["spread_model"] == "timestamped_order_book_half_spread"
    for key in "ABC":
        assert spread_aware["variants"][key]["trade_count"] == baseline["variants"][key]["trade_count"]
        for before, after in zip(baseline["variants"][key]["trades"], spread_aware["variants"][key]["trades"]):
            assert after["spread_cost_r"] > 0
            assert after["net_r"] < before["net_r"]
    from atlas.research.ict_vwap_rsi_backtest import _normalize_spread_snapshots, _spread_at
    normalized = _normalize_spread_snapshots([snapshots[0]])
    with pytest.raises(ValueError, match="stale"):
        _spread_at(rows[-1].timestamp, normalized, 60)


def test_regime_label_uses_only_completed_prefix_and_is_cached():
    from atlas.research.ict_vwap_rsi_backtest import _regime_at

    rows = _candles(100)
    cache = {}
    observed = _regime_at(rows, 80, cache)
    # Mutating only future bars must not alter the regime at index 80.
    future_changed = list(rows)
    for i in range(80, len(future_changed)):
        row = future_changed[i]
        future_changed[i] = OHLCV(
            row.timestamp, row.open, row.high * Decimal("3"),
            row.low / Decimal("3"), row.close * Decimal("2"),
            row.volume, row.symbol, row.timeframe, row.source
        )
    repeated = _regime_at(future_changed, 80, {})
    assert observed == repeated
    assert _regime_at(rows, 80, cache) is observed
    assert observed["regime"] in {
        "TRENDING_UP", "TRENDING_DOWN", "RANGE_OR_UNCLEAR",
        "VOLATILITY_EXPANSION", "VOLATILITY_COMPRESSION", "UNKNOWN"
    }


def test_trade_records_include_advisory_regime_metadata():
    result = compare_ict_vwap_rsi(_candles(120))
    for variant in result["variants"].values():
        assert "regime_breakdown" in variant
        for trade in variant["trades"]:
            assert trade["market_regime"]
            assert 0.0 <= trade["regime_confidence"] <= 1.0
            assert trade["regime_volatility"]
