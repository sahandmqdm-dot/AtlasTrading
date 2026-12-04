from datetime import UTC, datetime, timedelta
from dataclasses import replace
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.research.ict_vwap_rsi import evaluate_ict_vwap_rsi, evaluate_ict_vwap_rsi_series


def candles(n=60):
    now = datetime(2026, 12, 1, tzinfo=UTC)
    out = []
    for i in range(n):
        close = 100 + i * 0.1
        out.append(OHLCV(
            now - timedelta(minutes=n-i), Decimal(str(close-0.05)),
            Decimal(str(close+0.2)), Decimal(str(close-0.2)),
            Decimal(str(close)), Decimal("100"), "BTCUSDT", "1m", "bitget"
        ))
    return out


def test_insufficient_history_rejected():
    with pytest.raises(ValueError, match="at least"):
        evaluate_ict_vwap_rsi(candles(20))


def test_mixed_provider_rejected():
    rows = candles()
    rows[-1] = OHLCV(
        rows[-1].timestamp, rows[-1].open, rows[-1].high, rows[-1].low,
        rows[-1].close, rows[-1].volume, rows[-1].symbol, rows[-1].timeframe, "okx"
    )
    with pytest.raises(ValueError, match="mixed"):
        evaluate_ict_vwap_rsi(rows)


def test_output_is_research_only_and_never_order_signal():
    result = evaluate_ict_vwap_rsi(candles())
    assert result.status == "RESEARCH_ONLY"
    assert result.side in {"LONG", "SHORT", "HOLD"}
    assert isinstance(result.reasons, tuple)


def test_duplicate_timestamps_rejected():
    rows = candles()
    rows[-1] = OHLCV(
        rows[-2].timestamp, rows[-1].open, rows[-1].high, rows[-1].low,
        rows[-1].close, rows[-1].volume, rows[-1].symbol, rows[-1].timeframe, rows[-1].source
    )
    with pytest.raises(ValueError, match="unique"):
        evaluate_ict_vwap_rsi(rows)


def test_session_vwap_direct_and_streaming_paths_match_after_utc_reset():
    rows = [replace(row, timestamp=row.timestamp + timedelta(minutes=2)) for row in candles(60)]
    direct = evaluate_ict_vwap_rsi(rows, vwap_session_start_hour_utc=0)
    streamed = evaluate_ict_vwap_rsi_series(
        rows, start_index=30, vwap_session_start_hour_utc=0
    )[len(rows)]
    expected_typicals = [(float(row.high) + float(row.low) + float(row.close)) / 3 for row in rows[-2:]]
    expected_typical = sum(expected_typicals) / 2
    assert direct.vwap == pytest.approx(expected_typical)
    assert streamed.vwap == pytest.approx(direct.vwap)
    assert direct.vwap != pytest.approx(evaluate_ict_vwap_rsi(rows).vwap)
