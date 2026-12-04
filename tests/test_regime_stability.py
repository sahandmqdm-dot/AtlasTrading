from datetime import datetime, timezone, timedelta
import pytest
from atlas.analysis.regime_stability import RegimeObservation, evaluate_regime_stability


def obs(regime, i, confidence=0.8):
    return RegimeObservation(regime, confidence, datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(minutes=i))


def test_persistent_regime_is_stable():
    r=evaluate_regime_stability([obs("TREND",i,0.9) for i in range(6)])
    assert r.status=="STABLE" and r.dominant_share==1 and r.transition_count==0


def test_choppy_regime_is_unstable():
    r=evaluate_regime_stability([obs("TREND",0),obs("RANGE",1),obs("TREND",2),obs("RANGE",3),obs("TREND",4)])
    assert r.status=="UNSTABLE" and r.transition_count==4


def test_short_window_insufficient():
    r=evaluate_regime_stability([obs("RANGE",0),obs("RANGE",1)])
    assert r.status=="INSUFFICIENT_DATA"


def test_duplicate_or_out_of_order_timestamps_rejected():
    with pytest.raises(ValueError):
        evaluate_regime_stability([obs("TREND",1),obs("TREND",1)])
    with pytest.raises(ValueError):
        evaluate_regime_stability([obs("TREND",2),obs("TREND",1)])


def test_invalid_confidence_rejected():
    with pytest.raises(ValueError):
        evaluate_regime_stability([obs("RANGE",0,1.5)])
