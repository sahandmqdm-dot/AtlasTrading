from datetime import timedelta

from atlas.backtesting.validation import _funding_coverage
from tests.test_trading_system import candles


def test_funding_coverage_counts_off_candle_settlement_events_in_range():
    rows = candles("up", 100)
    rates = {
        (rows[index].timestamp + timedelta(minutes=7)).isoformat(): 0.0001
        for index in (0, 32, 64, 96)
    }
    count, coverage = _funding_coverage(rows, rates)
    assert count == 4
    assert coverage == 100.0
    assert _funding_coverage(rows, {rows[0].timestamp.isoformat(): 0.0001})[1] < 80.0


def test_funding_coverage_fails_closed_when_funding_missing():
    assert _funding_coverage(candles("up", 100), {}) == (0, 0.0)
