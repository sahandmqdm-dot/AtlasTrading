from atlas.analysis.regime_research_gate import evaluate_regime_research_gate


def test_stable_confirmed_conditions_research_clear():
    r=evaluate_regime_research_gate(raw_regime="TREND",raw_confidence=0.8,stable_regime="TREND",candidate_regime=None,stability_status="STABLE",stability_score=0.85,closed_candles=100)
    assert r.status=="RESEARCH_CLEAR" and r.research_allowed
    assert r.live_execution_authorized is False


def test_transition_or_candidate_causes_caution():
    r=evaluate_regime_research_gate(raw_regime="TRANSITION",raw_confidence=0.7,stable_regime="TREND",candidate_regime="RANGE",stability_status="STABLE",stability_score=0.8,closed_candles=100)
    assert r.status=="CAUTION" and not r.research_allowed and len(r.reasons)>=2


def test_insufficient_data_fails_closed():
    r=evaluate_regime_research_gate(raw_regime="RANGE",raw_confidence=0.9,stable_regime="RANGE",candidate_regime=None,stability_status="INSUFFICIENT_DATA",stability_score=0.9,closed_candles=30)
    assert r.status=="INSUFFICIENT_DATA" and not r.research_allowed


def test_low_confidence_and_low_stability_caution():
    r=evaluate_regime_research_gate(raw_regime="RANGE",raw_confidence=0.4,stable_regime="RANGE",candidate_regime=None,stability_status="UNSTABLE",stability_score=0.2,closed_candles=100)
    assert r.status=="CAUTION" and len(r.reasons)==3
