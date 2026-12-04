import pytest
from atlas.ai.adaptive_intelligence import AgentEvidence,build_regime_weights,evaluate_adaptive_consensus


def evidence_rows():
    return [AgentEvidence('a','TREND',100,.72,.18,.99,'market-source-1'),AgentEvidence('b','TREND',100,.68,.22,.95,'market-source-2'),AgentEvidence('c','TREND',100,.61,.30,.99,'market-source-1')]


def test_weight_shrinks_and_confidence_not_weight_driver():
    rows=evidence_rows()
    w=build_regime_weights(rows)
    assert w[0].weight>0
    rows2=[AgentEvidence(x.agent,x.regime,x.samples,x.accuracy,x.brier,.01,x.independence_group) for x in rows]
    assert build_regime_weights(rows2)==w


def test_insufficient_sample_unranked():
    w=build_regime_weights([AgentEvidence('x','RANGE',4,.99,.01,1,'g')])
    assert w[0].status=='UNRANKED' and w[0].weight==0


def test_consensus_group_correlation_and_threshold():
    w=build_regime_weights(evidence_rows())
    votes=[{'agent':'a','regime':'TREND','side':'LONG','confidence':.9,'independence_group':'market-source-1'}, {'agent':'b','regime':'TREND','side':'LONG','confidence':.8,'independence_group':'market-source-2'}, {'agent':'c','regime':'TREND','side':'SHORT','confidence':.95,'independence_group':'market-source-1'}]
    result=evaluate_adaptive_consensus(votes,w,minimum_effective_agents=1,minimum_agreement=.51,max_group_share=.65)
    assert result.status in ('ADVISORY_CONSENSUS','HOLD_INSUFFICIENT_EVIDENCE')
    assert result.execution_authorized is False
    assert result.effective_agents<=len(votes)


def test_all_missing_weights_fails_closed():
    r=evaluate_adaptive_consensus([{'agent':'z','regime':'TREND','side':'LONG','confidence':.99,'independence_group':'z'}],[])
    assert r.status=='HOLD_INSUFFICIENT_EVIDENCE'
    assert r.side=='NONE'


def test_invalid_metrics_rejected():
    with pytest.raises(ValueError):
        build_regime_weights([AgentEvidence('a','TREND',10,1.2,.1,.5,'g')])



def test_regime_weights_require_minimum_independent_time_blocks():
    rows = [AgentEvidence('agent', 'TREND', 120, .75, .2, .8, 'group-a', 1)]
    weight = build_regime_weights(rows, minimum_samples=30, minimum_time_blocks=30)[0]
    assert weight.status == 'UNRANKED'
    assert weight.weight == 0.0
    assert 'UTC-day blocks' in weight.reason

