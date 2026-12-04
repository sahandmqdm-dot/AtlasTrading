from test_trading_system import candles

from atlas.analysis.engine import _build_context
from atlas.backtesting.strategies import evaluate_strategy_suite, mean_reversion_strategy


def test_strategy_suite_has_four_independent_strategies():
    ctx = _build_context(candles("up", 180))
    signals = evaluate_strategy_suite(ctx)
    assert [s.strategy for s in signals] == ["trend", "breakout", "mean_reversion", "momentum"]
    assert all(0 <= s.confidence <= 1 for s in signals)


def test_mean_reversion_avoids_strong_trend_regimes():
    ctx = {
        "regime_detail": "strong_trend",
        "rsi": 10,
        "bollinger_position": 0.02,
        "macd_histogram": 1,
    }
    signal = mean_reversion_strategy(ctx)
    assert signal.side.value == "HOLD"
    assert "disabled" in signal.reasons[0]
