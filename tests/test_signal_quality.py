from atlas.trading.signal_quality import classify_market_regime, assess_signal_quality

def test_regime_detects_directional_efficiency():
    closes=[100+i for i in range(20)]
    highs=[x+0.4 for x in closes]; lows=[x-0.4 for x in closes]
    r=classify_market_regime(closes,highs,lows,1.0)
    assert r['regime']=='TREND'
    assert r['efficiency_ratio']>0.95

def test_regime_detects_range():
    closes=[100+(0.1 if i%2 else -0.1) for i in range(20)]
    highs=[x+0.4 for x in closes]; lows=[x-0.4 for x in closes]
    assert classify_market_regime(closes,highs,lows,0.5)['regime']=='RANGE'

def test_quality_accepts_high_quality_trend():
    r=assess_signal_quality(side='LONG',regime='TREND',efficiency_ratio=.7,volatility_ratio=1.0,momentum_pct=2,rsi=60,volume_ratio=1.8,breakout=True,trend_aligned=True)
    assert r['accepted'] and r['grade']=='A'

def test_range_without_breakout_rejected():
    r=assess_signal_quality(side='LONG',regime='RANGE',efficiency_ratio=.1,volatility_ratio=1,momentum_pct=.1,rsi=55,volume_ratio=1,breakout=False,trend_aligned=False)
    assert not r['accepted'] and 'Range without strong breakout penalty -25' in r['reasons']

def test_no_direction_has_zero_quality():
    r=assess_signal_quality(side='WAIT',regime='UNKNOWN',efficiency_ratio=None,volatility_ratio=None,momentum_pct=0,rsi=50,volume_ratio=0,breakout=False,trend_aligned=False)
    assert r['quality_score']==0 and not r['accepted']


def test_unknown_regime_is_fail_closed_even_with_high_score():
    r=assess_signal_quality(side='LONG',regime='UNKNOWN',efficiency_ratio=.9,
        volatility_ratio=1,momentum_pct=3,rsi=60,volume_ratio=2,
        breakout=True,trend_aligned=True)
    assert r['quality_score']>=60
    assert not r['accepted']


def test_volatility_expansion_extreme_is_rejected():
    r=assess_signal_quality(side='SHORT',regime='VOLATILITY_EXPANSION',
        efficiency_ratio=.5,volatility_ratio=3.1,momentum_pct=-2,rsi=40,
        volume_ratio=2,breakout=True,trend_aligned=True)
    assert not r['accepted']
