import pytest
from atlas.analysis.regime_conflict import RegimeTimeframeEvidence, evaluate_regime_conflict


def ev(regime, direction, confidence=0.8, transition=False):
    return RegimeTimeframeEvidence(regime,confidence,direction,transition)


def test_aligned_trend_across_timeframes_has_low_conflict():
    r=evaluate_regime_conflict({"15m":ev("TREND","UP"),"1h":ev("TREND","UP"),"4h":ev("TREND","UP")})
    assert r.direction_bias=="UP" and r.dominant_regime=="TREND" and not r.directional_conflict


def test_conflicting_directions_raise_score():
    r=evaluate_regime_conflict({"5m":ev("RANGE","DOWN"),"1h":ev("TREND","UP"),"4h":ev("TREND","UP")})
    assert r.directional_conflict and r.conflict_score>=35 and r.status!="CLEAR"


def test_transition_is_explicitly_warned():
    r=evaluate_regime_conflict({"15m":ev("TRANSITION","NONE"),"1h":ev("TREND","UP"),"4h":ev("TREND","UP")})
    assert "15m" in r.transition_timeframes and r.warnings


def test_confidence_low_votes_are_not_counted_as_regime():
    r=evaluate_regime_conflict({"15m":ev("RANGE","NONE",0.3),"1h":ev("TREND","UP"),"4h":ev("TREND","UP")})
    assert r.dominant_regime=="TREND"


def test_invalid_input_rejected():
    with pytest.raises(ValueError):
        evaluate_regime_conflict({"30m":ev("TREND","UP")})
