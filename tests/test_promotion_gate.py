from types import SimpleNamespace
import pytest
from atlas.research.promotion_gate import evaluate_promotion_gate


def reports():
    evidence=SimpleNamespace(status='PAPER_RESEARCH_READY',net_expectancy_r=.15)
    robustness=SimpleNamespace(status='ROBUST_CANDIDATE',robust_score=80)
    regimes=SimpleNamespace(status='RESEARCH_READY',regimes=(SimpleNamespace(regime='TREND',sufficient_sample=True,expectancy=.1),SimpleNamespace(regime='RANGE',sufficient_sample=True,expectancy=.05)))
    return evidence,robustness,regimes


def test_passes_only_when_all_layers_and_oos_positive_ratio_pass():
    e,r,g=reports()
    result=evaluate_promotion_gate(evidence_report=e,robustness_report=r,regime_report=g,walk_forward_returns=[1,2,-1,1,1])
    assert result.status=='PROMOTION_CANDIDATE'
    assert result.live_execution_authorized is False


def test_fragile_candidate_blocks_promotion():
    e,r,g=reports();r.status='FRAGILE'
    result=evaluate_promotion_gate(evidence_report=e,robustness_report=r,regime_report=g,walk_forward_returns=[1]*5)
    assert result.status=='BLOCKED'
    assert any('robustness' in reason.lower() for reason in result.reasons)


def test_regime_negative_edge_blocks():
    e,r,g=reports();g.regimes=(SimpleNamespace(regime='RANGE',sufficient_sample=True,expectancy=-.1),)
    result=evaluate_promotion_gate(evidence_report=e,robustness_report=r,regime_report=g,walk_forward_returns=[1]*5)
    assert result.status=='BLOCKED'


def test_missing_walk_forward_blocks():
    e,r,g=reports()
    assert evaluate_promotion_gate(evidence_report=e,robustness_report=r,regime_report=g,walk_forward_returns=[]).status=='BLOCKED'


@pytest.mark.parametrize('bad',[True,float('nan'),-1])
def test_threshold_validation(bad):
    e,r,g=reports()
    with pytest.raises(ValueError):
        evaluate_promotion_gate(evidence_report=e,robustness_report=r,regime_report=g,walk_forward_returns=[1],minimum_windows=bad)

