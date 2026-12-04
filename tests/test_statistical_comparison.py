import pytest
from atlas.research.statistical_comparison import summarize_returns, compare_strategies

def test_stats_basic_and_repeatable_bootstrap():
    a=summarize_returns([1,-.5,1.5,-1],bootstrap_runs=300,block_size=2,seed=2)
    b=summarize_returns([1,-.5,1.5,-1],bootstrap_runs=300,block_size=2,seed=2)
    assert a['n']==4 and a['mean_r']==.25 and a['win_rate_pct']==50
    assert a['mean_ci_block_bootstrap_95']==b['mean_ci_block_bootstrap_95']
    assert a['reliability']=='LOW_SAMPLE'

def test_empty_and_one_sample_report_insufficient():
    assert summarize_returns([])['reliability']=='INSUFFICIENT_SAMPLE'
    assert summarize_returns([.3])['std_r'] is None

def test_rejects_nan_inf_and_bool():
    for bad in ([float('nan')],[float('inf')],[True]):
        with pytest.raises(ValueError): summarize_returns(bad)

def test_paired_difference_requires_equal_lengths():
    report=compare_strategies({'model':[1,-1,2],'baseline':[0,0,0],'cash':[.1]},bootstrap_runs=300)
    assert report['paired_differences']['model__minus__baseline']['mean_difference_r']==pytest.approx(2/3)
    assert report['paired_differences']['model__minus__cash']['paired'] is False
    assert report['status']=='RESEARCH_ONLY'

def test_validates_bootstrap_parameters():
    with pytest.raises(ValueError): summarize_returns([1,2],bootstrap_runs=10)
    with pytest.raises(ValueError): summarize_returns([1,2],block_size=0)
