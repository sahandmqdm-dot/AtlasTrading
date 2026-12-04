from atlas.analysis.agent_performance import AgentObservation
from atlas.analysis.agent_regime_reliability import build_agent_regime_reliability_matrix
import pytest


def observations(agent, n=40, correct=True):
    return [AgentObservation(agent,"LONG" if (i%2==0 and correct) or (i%2==1 and not correct) else "SHORT",
                            "LONG" if i%2==0 else "SHORT","TREND",f"2026-01-{i+1:02d}T00:00:00Z") for i in range(n)]


def test_low_sample_is_not_reliable():
    m=build_agent_regime_reliability_matrix(observations("A",10),min_samples=20)
    assert m.rows[0].classification=="INSUFFICIENT_SAMPLE"


def test_reliable_requires_both_directions_and_confidence():
    m=build_agent_regime_reliability_matrix(observations("A",80),min_samples=30,min_wilson_lcb=0.55)
    assert m.rows[0].classification=="RESEARCH_RELIABLE"


def test_direction_bias_classified_separately():
    data=[AgentObservation("B","LONG","LONG","RANGE",f"2026-02-{i+1:02d}T00:00:00Z") for i in range(35)]
    m=build_agent_regime_reliability_matrix(data,min_samples=20,min_wilson_lcb=0.4)
    assert m.rows[0].classification=="DIRECTION_COVERAGE_MISSING"


def test_duplicate_observation_rejected_and_no_weight_changes():
    with pytest.raises(ValueError):
        build_agent_regime_reliability_matrix([AgentObservation("A","LONG","LONG","TREND","2026-01-01"),AgentObservation("A","SHORT","SHORT","TREND","2026-01-01")])
    m=build_agent_regime_reliability_matrix(observations("A",5))
    assert m.automatic_weight_changes is False
