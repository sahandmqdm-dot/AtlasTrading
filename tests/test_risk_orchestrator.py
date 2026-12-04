import pytest
from atlas.research.risk_orchestrator import orchestrate_research_risk


@pytest.fixture
def reports():
    return {
        'fleet': {'candidates': [{'status': 'RANKED', 'strategy_id': 's1'}], 'advisory_only': True, 'execution_enabled': False},
        'protection': {'status': 'NORMAL', 'reasons': [], 'advisory_only': True, 'execution_enabled': False},
        'correlation': {'high_correlation_pairs': [], 'warnings': [], 'advisory_only': True, 'execution_enabled': False},
        'stress': {'total_stress_loss_pct': 4.0, 'advisory_only': True, 'execution_enabled': False},
    }

def run(reports, **overrides):
    args = {'fleet_report': reports['fleet'], 'capital_protection_report': reports['protection'], 'correlation_report': reports['correlation'], 'stress_report': reports['stress']}
    args.update(overrides)
    return orchestrate_research_risk(**args)

def test_clear_requires_all_reports_and_no_warnings(reports):
    result = run(reports)
    assert result['status'] == 'RESEARCH_CLEAR'
    assert result['execution_enabled'] is False
    assert result['live_trading_authorized'] is False

def test_missing_optional_reports_caution(reports):
    result = run(reports, correlation_report=None, stress_report=None)
    assert result['status'] == 'CAUTION'
    assert len(result['warnings']) >= 2

def test_protection_stop_overrides_other_reports(reports):
    reports['protection']['status'] = 'STOP_RESEARCH_ALLOCATION'
    result = run(reports)
    assert result['status'] == 'STOP_RESEARCH_ALLOCATION'

def test_reduce_risk_protection(reports):
    reports['protection']['status'] = 'REDUCE_RISK'
    result = run(reports)
    assert result['status'] == 'REDUCE_RESEARCH_RISK'

def test_high_correlation_caution(reports):
    reports['correlation']['high_correlation_pairs'] = [{'strategy_a': 'a', 'strategy_b': 'b', 'correlation': .91}]
    result = run(reports)
    assert result['status'] == 'CAUTION'
    assert any('High correlation' in x for x in result['warnings'])

def test_stress_threshold_caution(reports):
    reports['stress']['total_stress_loss_pct'] = 12
    result = run(reports)
    assert result['status'] == 'CAUTION'

def test_no_ranked_candidate_insufficient(reports):
    reports['fleet']['candidates'] = [{'status': 'INELIGIBLE'}]
    assert run(reports)['status'] == 'INSUFFICIENT_DATA'

def test_rejects_execution_enabled_report(reports):
    reports['fleet']['execution_enabled'] = True
    with pytest.raises(ValueError):
        run(reports)
