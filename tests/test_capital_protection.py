import pytest
from atlas.research.capital_protection import evaluate_capital_protection


def test_normal_state_is_advisory_only():
    r=evaluate_capital_protection(equity=10000,current_drawdown_pct=2,daily_loss_pct=1,consecutive_losses=1,scenarios=[{'name':'shock','loss_pct':3}])
    assert r['status']=='NORMAL' and r['recommended_research_risk_budget_pct']==100
    assert r['execution_enabled'] is False and r['kill_switch_connected'] is False


def test_drawdown_warning_reduces_research_budget():
    r=evaluate_capital_protection(equity=10000,current_drawdown_pct=10,daily_loss_pct=1,consecutive_losses=0,scenarios=[])
    assert r['status']=='REDUCE_RISK' and r['recommended_research_risk_budget_pct']==50


def test_hard_threshold_stops_research_allocation():
    r=evaluate_capital_protection(equity=10000,current_drawdown_pct=16,daily_loss_pct=0,consecutive_losses=0,scenarios=[])
    assert r['status']=='STOP_RESEARCH_ALLOCATION' and r['recommended_research_risk_budget_pct']==0


def test_stress_breach_caps_budget_even_without_drawdown_warning():
    r=evaluate_capital_protection(equity=10000,current_drawdown_pct=1,daily_loss_pct=1,consecutive_losses=0,scenarios=[{'name':'crash','loss_pct':12}])
    assert r['status']=='REDUCE_RISK' and r['recommended_research_risk_budget_pct']==25
    assert r['scenario_results'][0]['equity_after_stress']==8800


def test_invalid_equity_thresholds_and_loss_values_rejected():
    with pytest.raises(ValueError):
        evaluate_capital_protection(equity=0,current_drawdown_pct=1,daily_loss_pct=1,consecutive_losses=0,scenarios=[])
    with pytest.raises(ValueError):
        evaluate_capital_protection(equity=100,current_drawdown_pct=1,daily_loss_pct=1,consecutive_losses=0,scenarios=[{'name':'bad','loss_pct':float('nan')}])


def test_stress_scenario_builder_explicit_assumptions():
    from atlas.research.capital_protection import build_stress_scenarios
    r=build_stress_scenarios(market_shock_pct=20,correlation_shock=.95,liquidity_haircut_pct=8,funding_cost_pct=1.5)
    names={x['name'] for x in r['scenarios']}
    assert {'MARKET_SHOCK','LIQUIDITY_HAIRCUT','FUNDING_COST','CORRELATION_BREAKDOWN'}<=names
    assert r['execution_enabled'] is False
    with pytest.raises(ValueError):
        build_stress_scenarios(market_shock_pct=120)


def test_weighted_stress_simulation_compounds_cost_assumptions():
    from atlas.research.capital_protection import simulate_portfolio_stress
    out=simulate_portfolio_stress(equity=10000,weights_pct={'trend':60,'range':40},strategy_shocks_pct={'trend':20,'range':10},funding_cost_pct=1,liquidity_haircut_pct=2)
    assert out['weighted_strategy_loss_pct']==16
    assert out['total_stress_loss_pct']==19
    assert out['stress_loss_amount']==1900
    assert out['equity_after_stress']==8100
    assert out['execution_enabled'] is False


def test_stress_simulator_rejects_mismatched_weights():
    from atlas.research.capital_protection import simulate_portfolio_stress
    with pytest.raises(ValueError,match='match exactly'):
        simulate_portfolio_stress(equity=1000,weights_pct={'a':100},strategy_shocks_pct={'b':10})
