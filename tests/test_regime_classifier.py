from atlas.analysis.regime import classify_regime

def test_trend_up():
    r=classify_regime(ema_fast=110,ema_slow=100,atr_pct=2,trend_strength=.3,volume_ratio=1.2)
    assert r.label=="trend_up"

def test_high_volatility_priority():
    r=classify_regime(ema_fast=110,ema_slow=100,atr_pct=6,trend_strength=.3,volume_ratio=1.2)
    assert r.label=="high_volatility"

def test_nonfinite_fails_closed():
    r=classify_regime(ema_fast=float("nan"),ema_slow=100,atr_pct=2,trend_strength=.3,volume_ratio=1)
    assert r.label=="unknown" and r.confidence==0
