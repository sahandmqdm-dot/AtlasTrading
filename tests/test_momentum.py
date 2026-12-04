import pandas as pd
import pytest
from atlas.analysis.momentum import analyze_momentum


def test_momentum_returns_advisory_snapshot_for_uptrend():
    frame = pd.DataFrame({'close': [100 + i for i in range(80)]})
    result = analyze_momentum(frame)
    assert result.rsi_14 == pytest.approx(100.0)
    assert result.regime == 'BULL_MOMENTUM'
    assert result.state == 'OVERBOUGHT'
    assert result.advisory_only is True


def test_flat_market_rsi_neutral():
    result = analyze_momentum(pd.DataFrame({'close': [100.0] * 80}))
    assert result.rsi_14 == pytest.approx(50.0)
    assert result.state == 'MID_RANGE'


def test_downtrend_rsi_zero():
    result = analyze_momentum(pd.DataFrame({'close': [200 - i for i in range(80)]}))
    assert result.rsi_14 == pytest.approx(0.0)
    assert result.regime == 'BEAR_MOMENTUM'


def test_reject_missing_close_and_bad_data():
    with pytest.raises(ValueError):
        analyze_momentum(pd.DataFrame({'open': [1, 2]}))
    with pytest.raises(ValueError):
        analyze_momentum(pd.DataFrame({'close': [1.0] * 80 + [float('nan')]}))


def test_insufficient_history_rejected():
    with pytest.raises(ValueError):
        analyze_momentum(pd.DataFrame({'close': range(10)}))
