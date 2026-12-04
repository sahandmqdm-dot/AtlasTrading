import pytest
from atlas.research.correlation_portfolio import analyze_strategy_returns


def make(rows):
    return [(f'2026-01-{i+1:02d}T00:00:00Z',v) for i,v in enumerate(rows)]


def test_detects_identical_strategy_correlation():
    x=[0.01,-0.02,0.03,-0.01,0.02,0.01,-0.03,0.02,0.01,-0.01,0.02,0.03,-0.01,0.01,0.02,-0.02,0.01,0.02,-0.01,0.03]
    result=analyze_strategy_returns({'alpha':make(x),'beta':make(x)},min_correlation_observations=20)
    assert result['correlation_matrix']['alpha']['beta']==1.0
    assert result['high_correlation_pairs'][0]['correlation']==1.0
    assert result['portfolio_comparison']['equal_weight']['observations']==20


def test_strict_timestamp_intersection_does_not_zero_fill():
    a=make([.01,-.02,.03,-.01,.02])
    b=make([.02,-.01,.01,.03,-.02])
    b=b[1:]
    out=analyze_strategy_returns({'a':a,'b':b},min_correlation_observations=2)
    assert out['common_observations']==4
    assert out['timestamp_alignment'].startswith('strict intersection')


def test_duplicate_timestamps_and_bad_returns_fail_closed():
    rows=[('2026-01-01T00:00:00Z',.01),('2026-01-01T00:00:00+00:00',.02)]
    with pytest.raises(ValueError,match='duplicate timestamp'):
        analyze_strategy_returns({'a':rows,'b':make([.01,.02])},min_correlation_observations=2)
    with pytest.raises(ValueError,match='finite'):
        analyze_strategy_returns({'a':make([float('nan')]),'b':make([.01])})


def test_short_sample_warns_and_correlations_are_unavailable():
    out=analyze_strategy_returns({'a':make([.01,.02,.03]),'b':make([-.01,.02,-.03])},min_correlation_observations=10)
    assert out['correlation_matrix']['a']['b'] is None
    assert out['warnings']
    assert out['execution_enabled'] is False


def test_correlation_penalty_reduces_weight_for_clustered_candidate():
    from atlas.research.correlation_portfolio import allocate_correlation_penalized_research_weights
    fleet={'candidates':[{'strategy_id':'a','version':'1','status':'RANKED','score':10,'expectancy_net_r_mean':.2,'drawdown_r_mean':1},
                         {'strategy_id':'b','version':'1','status':'RANKED','score':10,'expectancy_net_r_mean':.2,'drawdown_r_mean':1},
                         {'strategy_id':'c','version':'1','status':'RANKED','score':10,'expectancy_net_r_mean':.2,'drawdown_r_mean':1}]}
    corr={'high_correlation_pairs':[{'strategy_a':'a@1','strategy_b':'b@1','correlation':.95}]}
    out=allocate_correlation_penalized_research_weights(fleet,corr,risk_budget_pct=90,max_weight_pct=80)
    weights={x['strategy']:x['weight_pct'] for x in out['allocations']}
    assert weights['c@1']>weights['a@1']
    assert weights['c@1']>weights['b@1']
    assert out['execution_enabled'] is False


def test_regime_metrics_and_rolling_correlation_and_cvar():
    from atlas.research.correlation_portfolio import analyze_regime_conditioned_risk
    a=make([.01,-.02,.03,-.01,.02,.01,-.03,.02,.01,-.01,.02,.03,-.01,.01,.02,-.02,.01,.02,-.01,.03])
    b=make([.01,-.02,.03,-.01,.02,.01,-.03,.02,.01,-.01,.02,.03,-.01,.01,.02,-.02,.01,.02,-.01,.03])
    labels={ts:('TREND' if i<10 else 'VOLATILITY') for i,(ts,_) in enumerate(a)}
    result=analyze_regime_conditioned_risk({'a':a,'b':b},labels,rolling_window=5,min_regime_observations=5,tail_pct=20)
    assert result['regime_metrics']['TREND']['status']=='DESCRIPTIVE'
    assert result['rolling_correlations']
    assert result['portfolio_tail_risk']['cvar_loss_pct'] is not None
    assert result['execution_enabled'] is False


def test_regime_engine_rejects_bad_weights_and_missing_regimes():
    from atlas.research.correlation_portfolio import analyze_regime_conditioned_risk
    a=make([.01,.02,.03,.01,.02]); b=make([.02,.01,.03,.02,.01]); labels={ts:'RANGE' for ts,_ in a}
    with pytest.raises(ValueError,match='weights'):
        analyze_regime_conditioned_risk({'a':a,'b':b},labels,weights={'a':1})
    with pytest.raises(ValueError,match='insufficient common'):
        analyze_regime_conditioned_risk({'a':a,'b':b},{})


def test_rolling_correlation_alerts_flag_high_and_shift():
    from atlas.research.correlation_portfolio import analyze_regime_conditioned_risk
    # first segment identical, then inverse returns: rolling correlation shifts
    vals=[.01,.02,-.01,.03,-.02,.01,.02,-.03,.01,.02,.03,-.01,.02,-.02,.01,.03,-.01,.02,.01,-.03]
    other=vals[:10]+[-v for v in vals[10:]]
    a=make(vals); b=make(other); labels={ts:'TREND' for ts,_ in a}
    out=analyze_regime_conditioned_risk({'a':a,'b':b},labels,rolling_window=5,min_regime_observations=5)
    kinds={x['type'] for x in out['rolling_correlation_alerts']}
    assert 'HIGH_ROLLING_CORRELATION' in kinds
    assert 'CORRELATION_SHIFT' in kinds
