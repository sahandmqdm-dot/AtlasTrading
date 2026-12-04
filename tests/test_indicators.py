import numpy as np
import pandas as pd
import pytest
from atlas.analysis.indicators import analyze_indicators


def candles(close):
    c=np.asarray(close,dtype=float)
    return pd.DataFrame({'close':c,'high':c*1.01,'low':c*.99})


def test_suite_values_are_finite_and_advisory():
    frame=candles(np.linspace(100,180,120))
    result=analyze_indicators(frame)
    assert result.advisory_only
    assert result.rsi_7==100 and result.rsi_14==100 and result.rsi_21==100
    assert result.atr_14>0 and result.atr_pct>0
    assert result.macd_histogram>0
    assert all(np.isfinite(v) for v in [result.macd,result.macd_signal,result.adx_14,result.plus_di_14,result.minus_di_14,result.atr_14])


def test_flat_market_is_neutral_rsi():
    result=analyze_indicators(candles([100]*100))
    assert result.rsi_14==50
    assert result.atr_14>0


def test_downtrend_rsi_and_macd_direction():
    result=analyze_indicators(candles(np.linspace(180,100,120)))
    assert result.rsi_14==0
    assert result.macd_histogram<0


def test_bad_ohlc_and_short_history_rejected():
    with pytest.raises(ValueError): analyze_indicators(candles([100]*50))
    frame=candles([100]*80); frame.loc[2,'high']=80
    with pytest.raises(ValueError): analyze_indicators(frame)
