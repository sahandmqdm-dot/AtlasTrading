import numpy as np, pandas as pd, pytest
from atlas.analysis.causal_regime_detector import classify_closed_ohlcv

def candles(n=100, trend=0.0, volatility=0.3):
    rng=np.random.default_rng(42); close=100+np.cumsum(np.full(n,trend)+rng.normal(0,volatility,n))
    return pd.DataFrame({'close':close,'high':close+abs(rng.normal(.2,.1,n)),'low':close-abs(rng.normal(.2,.1,n))})

def test_detector_returns_valid_report_and_causal_contract():
    r=classify_closed_ohlcv(candles())
    assert r.regime in {'TREND','RANGE','HIGH_VOLATILITY','BREAKOUT','TRANSITION'}
    assert 0<=r.confidence<=1 and r.closed_bars_only and r.advisory_only
    assert r.bars_used==99

def test_uptrend_classifies_trend_or_transition():
    r=classify_closed_ohlcv(candles(trend=.7,volatility=.08))
    assert r.trend_direction=='UP'
    assert r.regime in {"TREND","TRANSITION","BREAKOUT"}

def test_invalid_data_and_short_history_fail_closed():
    with pytest.raises(ValueError): classify_closed_ohlcv(candles(30))
    x=candles(); x.loc[4,'close']=float('nan')
    with pytest.raises(ValueError): classify_closed_ohlcv(x)
    with pytest.raises(ValueError): classify_closed_ohlcv(candles(),lookback=3)

def test_breakout_buffer_and_threshold_validation():
    with pytest.raises(ValueError): classify_closed_ohlcv(candles(),breakout_buffer_atr=float('nan'))
    with pytest.raises(ValueError): classify_closed_ohlcv(candles(),high_vol_atr_pct=-1)
