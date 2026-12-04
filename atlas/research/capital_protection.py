"""Capital protection and portfolio stress scenarios. Research-only; never executes trades."""
from __future__ import annotations
from math import isfinite


def _finite(value, label):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(float(value)):
        raise ValueError(f'{label} must be finite numeric')
    return float(value)



def evaluate_capital_protection(*, equity, current_drawdown_pct, daily_loss_pct, consecutive_losses, scenarios, max_drawdown_pct=15.0, daily_loss_limit_pct=5.0, max_consecutive_losses=5, warning_drawdown_pct=8.0, scenario_loss_limit_pct=10.0):
    """Evaluate risk state from percent metrics and scenario losses (loss values positive percentages).
    Fail-closed on invalid input. Outputs advisory risk states, not operational kill-switches.
    """
    equity=_finite(equity,'equity'); dd=_finite(current_drawdown_pct,'current_drawdown_pct'); daily=_finite(daily_loss_pct,'daily_loss_pct')
    if equity<=0: raise ValueError('equity must be positive')
    if dd<0 or daily<0: raise ValueError('loss percentages must be nonnegative')
    if isinstance(consecutive_losses,bool) or not isinstance(consecutive_losses,int) or consecutive_losses<0: raise ValueError('consecutive_losses must be nonnegative integer')
    thresholds={
        'max_drawdown_pct':_finite(max_drawdown_pct,'max_drawdown_pct'),
        'daily_loss_limit_pct':_finite(daily_loss_limit_pct,'daily_loss_limit_pct'),
        'max_consecutive_losses':max_consecutive_losses,
        'warning_drawdown_pct':_finite(warning_drawdown_pct,'warning_drawdown_pct'),
        'scenario_loss_limit_pct':_finite(scenario_loss_limit_pct,'scenario_loss_limit_pct'),
    }
    if not 0< thresholds['warning_drawdown_pct']<=thresholds['max_drawdown_pct']<=100: raise ValueError('drawdown thresholds invalid')
    if not 0<thresholds['daily_loss_limit_pct']<=100 or not 0<thresholds['scenario_loss_limit_pct']<=100: raise ValueError('loss thresholds invalid')
    if isinstance(max_consecutive_losses,bool) or not isinstance(max_consecutive_losses,int) or max_consecutive_losses<1: raise ValueError('max_consecutive_losses must be positive integer')
    if not isinstance(scenarios,(list,tuple)): raise ValueError('scenarios must be a list')
    parsed=[]
    for item in scenarios:
        if not isinstance(item,dict) or not isinstance(item.get('name'),str) or not item['name'].strip(): raise ValueError('scenario name required')
        loss=_finite(item.get('loss_pct'),'scenario loss_pct')
        if not 0<=loss<=100: raise ValueError('scenario loss_pct must be between 0 and 100')
        parsed.append({'name':item['name'].strip(),'loss_pct':loss,'equity_after_stress':round(equity*(1-loss/100),8)})
    reasons=[]; status='NORMAL'; recommended_risk_budget_pct=100.0
    if dd>=thresholds['max_drawdown_pct'] or daily>=thresholds['daily_loss_limit_pct'] or consecutive_losses>=max_consecutive_losses:
        status='STOP_RESEARCH_ALLOCATION'; recommended_risk_budget_pct=0.0; reasons.append('Hard research allocation stop threshold reached.')
    elif dd>=thresholds['warning_drawdown_pct']:
        status='REDUCE_RISK'; recommended_risk_budget_pct=50.0; reasons.append('Drawdown warning zone; research risk budget reduced by heuristic.')
    max_stress=max((s['loss_pct'] for s in parsed),default=0.0)
    if max_stress>=thresholds['scenario_loss_limit_pct']:
        if status=='NORMAL': status='REDUCE_RISK'
        recommended_risk_budget_pct=min(recommended_risk_budget_pct,25.0)
        reasons.append('Stress scenario exceeds threshold; research budget capped by heuristic.')
    if status=='NORMAL': reasons.append('No configured research allocation threshold breached; this is not a safety guarantee.')
    return {'status':status,'equity_reference':equity,'current_drawdown_pct':dd,'daily_loss_pct':daily,'consecutive_losses':consecutive_losses,
        'scenario_results':parsed,'worst_scenario_loss_pct':max_stress,'recommended_research_risk_budget_pct':recommended_risk_budget_pct,
        'thresholds':thresholds,'reasons':reasons,'advisory_only':True,'execution_enabled':False,'kill_switch_connected':False}


def build_stress_scenarios(*, market_shock_pct, correlation_shock=None, liquidity_haircut_pct=0.0, funding_cost_pct=0.0, scenarios=None):
    """Compose deterministic scenario definitions. Values are stress assumptions, not forecasts."""
    market=_finite(market_shock_pct,'market_shock_pct')
    liq=_finite(liquidity_haircut_pct,'liquidity_haircut_pct')
    funding=_finite(funding_cost_pct,'funding_cost_pct')
    if not 0<=market<=100 or not 0<=liq<=100 or funding<0: raise ValueError('scenario assumptions out of range')
    if correlation_shock is not None:
        corr=_finite(correlation_shock,'correlation_shock')
        if not -1<=corr<=1: raise ValueError('correlation_shock must be within [-1,1]')
    if scenarios is not None and not isinstance(scenarios,(list,tuple)): raise ValueError('scenarios must be a list')
    definitions=list(scenarios or [])
    definitions.extend([
        {'name':'MARKET_SHOCK','loss_pct':market},
        {'name':'LIQUIDITY_HAIRCUT','loss_pct':liq},
        {'name':'FUNDING_COST','loss_pct':funding},
    ])
    if correlation_shock is not None: definitions.append({'name':'CORRELATION_BREAKDOWN','loss_pct':market})
    return {'scenarios':definitions,'assumptions':{'market_shock_pct':market,'correlation_shock':correlation_shock,'liquidity_haircut_pct':liq,'funding_cost_pct':funding},'advisory_only':True,'execution_enabled':False}


def simulate_portfolio_stress(*, equity, weights_pct, strategy_shocks_pct, funding_cost_pct=0.0, liquidity_haircut_pct=0.0):
    """Apply explicit per-strategy stress returns with portfolio weights, then costs/haircuts.
    Weights must cover shocks exactly. Stress inputs are positive loss percentages.
    """
    equity=_finite(equity,'equity'); funding=_finite(funding_cost_pct,'funding_cost_pct'); liquidity=_finite(liquidity_haircut_pct,'liquidity_haircut_pct')
    if equity<=0: raise ValueError('equity must be positive')
    if not isinstance(weights_pct,dict) or not isinstance(strategy_shocks_pct,dict) or set(weights_pct)!=set(strategy_shocks_pct) or not weights_pct: raise ValueError('weights and shocks must match exactly')
    if funding<0 or not 0<=liquidity<=100: raise ValueError('funding/liquidity out of range')
    weights={}; shocks={}
    for key,value in weights_pct.items():
        if not isinstance(key,str) or not key.strip(): raise ValueError('strategy key invalid')
        w=_finite(value,f'weight {key}'); shock=_finite(strategy_shocks_pct[key],f'shock {key}')
        if w<0 or shock<0 or shock>100: raise ValueError('weights and loss shocks must be nonnegative and shocks <=100')
        weights[key]=w; shocks[key]=shock
    total=sum(weights.values())
    if total<=0: raise ValueError('weights must sum positive')
    norm={k:v/total for k,v in weights.items()}
    base_loss_pct=sum(norm[k]*shocks[k] for k in norm)
    # funding cost and liquidity haircut are additive portfolio-level stress assumptions.
    total_loss_pct=min(100.0,base_loss_pct+funding+liquidity)
    loss_amount=equity*total_loss_pct/100
    return {'status':'RESEARCH_ONLY','normalized_weights_pct':{k:round(v*100,6) for k,v in norm.items()},
        'strategy_contributions_loss_pct':{k:round(norm[k]*shocks[k],6) for k in norm},
        'weighted_strategy_loss_pct':round(base_loss_pct,6),'funding_cost_pct':funding,'liquidity_haircut_pct':liquidity,
        'total_stress_loss_pct':round(total_loss_pct,6),'stress_loss_amount':round(loss_amount,8),'equity_after_stress':round(equity-loss_amount,8),
        'advisory_only':True,'execution_enabled':False}
