import pytest
from atlas.research.portfolio_allocator import allocate_research_weights

def fleet():
 return {'candidates':[{'strategy_id':f's{i}','version':'1','status':'RANKED','score':float(score),'expectancy_net_r_mean':0.1,'drawdown_r_mean':2} for i,score in enumerate([20,15,10,5])]+[{'strategy_id':'bad','version':'1','status':'INELIGIBLE','score':99,'expectancy_net_r_mean':1,'drawdown_r_mean':1}]}

def test_caps_weights_and_excludes_ineligible():
 r=allocate_research_weights(fleet(),risk_budget_pct=10,max_weight_pct=30)
 assert r['execution_enabled'] is False
 assert r['allocated_pct']<=10
 assert all(x['weight_pct']<=30 for x in r['allocations'])
 assert not any('bad@1'==x['strategy'] for x in r['allocations'])
 assert r['correlation_adjusted'] is False

def test_negative_or_low_score_rejected():
 f={'candidates':[{'strategy_id':'x','version':'1','status':'RANKED','score':-1,'expectancy_net_r_mean':1,'drawdown_r_mean':2}]}
 r=allocate_research_weights(f)
 assert not r['allocations'] and r['unallocated_pct']==1

def test_budget_can_remain_unallocated_due_to_caps():
 r=allocate_research_weights(fleet(),risk_budget_pct=100,max_weight_pct=20)
 assert r['allocated_pct']<=80
 assert r['unallocated_pct']>=20

def test_invalid_risk_budget_rejected():
 with pytest.raises(ValueError): allocate_research_weights(fleet(),risk_budget_pct=0)
 with pytest.raises(ValueError): allocate_research_weights(fleet(),max_weight_pct=101)
