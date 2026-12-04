import numpy as np,pandas as pd,pytest
from atlas.analysis.indicators import analyze_indicators
from atlas.analysis.regime import classify_regime
from atlas.analysis.multitimeframe import evaluate_timeframes

def snap(prices):
 c=np.array(prices,float); f=pd.DataFrame({'close':c,'high':c*1.005,'low':c*.995}); return analyze_indicators(f)
def test_trend_regime_classified():
 r=classify_regime(snap(np.linspace(100,180,100))); assert r.regime.startswith('TRENDING_') and r.advisory_only

def test_atr_compression_expansion_flags():
 r=classify_regime(snap(np.linspace(100,120,100)),atr_pct_history=tuple([2.0]*7+[.8,.8,.8])); assert r.compression
 r2=classify_regime(snap(np.linspace(100,120,100)),atr_pct_history=tuple([1.0]*7+[2.0,2.0,2.0])); assert r2.expansion

def test_mtf_aligned_and_conflict():
 aligned=evaluate_timeframes({'15m':'BULLISH','1h':'BULLISH','4h':'BULLISH'}); assert aligned.alignment=='ALIGNED' and aligned.bias=='LONG_BIAS'
 conflict=evaluate_timeframes({'5m':'BEARISH','15m':'BEARISH','1h':'BULLISH','4h':'BULLISH'}); assert conflict.alignment=='CONFLICT' and conflict.blockers

def test_mtf_rejects_unknown_timeframe():
 with pytest.raises(ValueError): evaluate_timeframes({'2m':'BULLISH'})


def test_atr_regime_metrics_are_reported():
    report = classify_regime(snap(np.linspace(100, 120, 100)), atr_pct_history=tuple([2.0] * 7 + [0.8] * 3))
    assert report.baseline_atr_pct == pytest.approx(2.0)
    assert report.recent_atr_pct == pytest.approx(0.8)
    assert report.atr_ratio == pytest.approx(0.4)
    assert report.compression is True
    assert report.advisory_only is True


@pytest.mark.parametrize("bad_history", [(-1.0,), (float("nan"),), (float("inf"),), (True,), ("1.0",)])
def test_invalid_atr_history_rejected(bad_history):
    with pytest.raises(ValueError):
        classify_regime(snap(np.linspace(100, 120, 100)), atr_pct_history=bad_history)


def test_atr_history_wrong_container_rejected():
    with pytest.raises(ValueError):
        classify_regime(snap(np.linspace(100, 120, 100)), atr_pct_history="1,2,3")

@pytest.mark.parametrize("recent,expected", [(0.75, True), (1.5, False)])
def test_atr_compression_threshold_boundary(recent, expected):
    report = classify_regime(snap(np.linspace(100, 120, 100)), atr_pct_history=tuple([1.0] * 7 + [recent] * 3))
    if recent == 0.75:
        assert report.compression is expected
    else:
        assert report.expansion is True


def test_zero_atr_baseline_does_not_create_infinite_ratio():
    report = classify_regime(snap(np.linspace(100, 120, 100)), atr_pct_history=tuple([0.0] * 7 + [1.0] * 3))
    assert report.baseline_atr_pct == 0.0
    assert report.atr_ratio is None
    assert report.expansion is False
    assert report.advisory_only is True


def test_high_volatility_takes_priority_over_trend_label():
    indicators = snap(np.linspace(100, 180, 100))
    # Force high-vol label while preserving the strongly directional indicators.
    from dataclasses import replace
    high_vol = replace(indicators, volatility_regime="HIGH")
    report = classify_regime(high_vol)
    assert report.trend_direction == "UP"
    assert report.trend_strength == "STRONG"
    assert report.regime == "VOLATILITY_EXPANSION"
