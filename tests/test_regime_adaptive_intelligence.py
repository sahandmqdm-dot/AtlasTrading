import pytest
from atlas.analysis.agent_performance import AgentObservation
from atlas.analysis.regime_adaptive_intelligence import canonical_regime, evaluate_regime_adaptive_performance, REGIMES

def test_regime_aliases_and_unknown_fail_into_transition():
    assert canonical_regime('TRENDING_UP') == 'TREND'
    assert canonical_regime('VOLATILITY_EXPANSION') == 'HIGH_VOLATILITY'
    assert canonical_regime('range_or_unclear') == 'RANGE'
    assert canonical_regime('strong_trend') == 'TREND'
    assert canonical_regime('volatile_range') == 'HIGH_VOLATILITY'
    assert canonical_regime('breakout') == 'BREAKOUT'
    assert canonical_regime('unrecognized classifier label') == 'TRANSITION'
    with pytest.raises(ValueError): canonical_regime('')

def test_agent_performance_is_partitioned_by_canonical_regime_and_not_weighted():
    obs=[AgentObservation('rsi','LONG','LONG','RANGE_OR_UNCLEAR','2026-01-01T00:00:00Z'),
         AgentObservation('rsi','LONG','SHORT','RANGE','2026-01-02T00:00:00Z'),
         AgentObservation('rsi','SHORT','SHORT','TRENDING_UP','2026-01-03T00:00:00Z')]
    report=evaluate_regime_adaptive_performance(obs,minimum_samples=2)
    assert report.sample_counts == (('TREND',1),('RANGE',2),('HIGH_VOLATILITY',0),('BREAKOUT',0),('TRANSITION',0))
    assert len(report.rows)==2
    range_row=next(r for r in report.rows if '[RANGE]' in r.agent)
    assert range_row.samples==2 and range_row.eligible_for_weighting
    assert report.weight_updates_enabled is False

def test_duplicate_agent_timestamp_rejected_and_bad_minimum_rejected():
    x=AgentObservation('a','LONG','LONG','TREND','2026-01-01T00:00:00Z')
    with pytest.raises(ValueError): evaluate_regime_adaptive_performance([x,x])
    with pytest.raises(ValueError): evaluate_regime_adaptive_performance([],minimum_samples=0)

def test_all_five_regimes_are_present_even_when_empty():
    report=evaluate_regime_adaptive_performance([])
    assert report.regimes == REGIMES
    assert all(n==0 for _,n in report.sample_counts)
