import pytest
import hashlib
from atlas.research.strategy_fleet import rank_strategy_fleet

REGIMES=['TRENDING_UP','TRENDING_DOWN','RANGE']
def cost_evidence():
    return {
        'schema_version': 1, 'venue_id': 'bitget',
        'market_data_venue': 'bitget', 'funding_venue': 'bitget', 'spread_venue': 'bitget',
        'same_venue': True,
        'funding_model': 'realized_exchange_settlements',
        'funding_coverage_complete': True, 'funding_settlements_count': 4,
        'spread_model': 'timestamped_order_book_half_spread',
        'spread_coverage_eligible': True, 'spread_snapshot_count': 100,
        'fee_model': 'configured_exchange_fee_schedule', 'fee_bps_per_side': 5.0,
        'slippage_model': 'conservative_fixed_bps', 'slippage_bps_per_side': 2.0,
    }


def candidate(name, version='1'):
    ev=[]
    for i,reg in enumerate(REGIMES):
        digest=hashlib.sha256(f'{name}-data-{i}'.encode()).hexdigest()
        ev.append({'evaluation_id':f'{name}-run-{i}', 'oos':True,'costs_included':True,
            'dataset_fingerprint':digest, 'cost_evidence':cost_evidence(), 'regime':reg,
            'metrics':{'expectancy_net_r':0.12+i*0.02,'max_drawdown_r':2+i,'profit_factor_net':1.5+i*.1,'trade_count':110}})
    return {'strategy_id':name,'version':version,'evaluations':ev}
def test_ranks_only_candidates_with_minimum_costed_oos_and_regime_coverage():
    report=rank_strategy_fleet([candidate('alpha'),candidate('beta')])
    assert report['ranked_count']==2
    assert report['candidates'][0]['rank']==1
    assert report['execution_enabled'] is False

def test_repeated_dataset_not_counted_as_independent_evidence():
    c=candidate('alpha'); c['evaluations'][1]['dataset_fingerprint']=c['evaluations'][0]['dataset_fingerprint']
    report=rank_strategy_fleet([c])
    assert report['candidates'][0]['evaluation_count']==2
    assert report['candidates'][0]['status']=='INELIGIBLE'

def test_insample_gross_and_unknown_regime_are_ignored():
    c=candidate('alpha'); c['evaluations'][0]['oos']=False; c['evaluations'][1]['costs_included']=False
    report=rank_strategy_fleet([c])
    assert report['ranked_count']==0
    assert report['candidates'][0]['status']=='INELIGIBLE'

def test_duplicate_strategy_version_rejected_and_validation():
    with pytest.raises(ValueError,match='duplicate'):
        rank_strategy_fleet([candidate('alpha'),candidate('alpha')])
    with pytest.raises(ValueError): rank_strategy_fleet([],min_regimes=0)

def test_drawdown_ceiling_blocks_rank():
    c=candidate('alpha')
    for e in c['evaluations']: e['metrics']['max_drawdown_r']=50
    report=rank_strategy_fleet([c],max_drawdown_r=10)
    assert report['candidates'][0]['status']=='INELIGIBLE'

def test_negative_expectancy_and_low_consistency_cannot_rank():
    c=candidate('alpha')
    for e in c['evaluations']: e['metrics']['expectancy_net_r']=-0.05
    assert rank_strategy_fleet([c])['ranked_count']==0
    c=candidate('beta')
    for e in c['evaluations']: e['metrics']['expectancy_net_r']=-0.01
    assert rank_strategy_fleet([c])['ranked_count']==0


def test_registry_adapter_uses_recorded_metrics_and_real_regimes_only(tmp_path):
    from atlas.research.strategy_registry import StrategyRegistry
    from atlas.research.strategy_fleet import rank_registered_strategy_fleet
    registry = StrategyRegistry(tmp_path / 'strategy-registry.sqlite3')
    registry.register('registered-alpha', '1.0', {'rule': 'immutable'})
    regimes = ['TRENDING_UP', 'TRENDING_DOWN', 'RANGE']
    for index, regime in enumerate(regimes):
        start = f'2026-01-0{index + 1}T00:00:00Z'
        end = f'2026-01-0{index + 2}T00:00:00Z'
        registry.record_evaluation(
            evaluation_id=f'eval-{index}', strategy_id='registered-alpha', version='1.0',
            dataset_manifest={'sha256': hashlib.sha256(f'dataset-{index}'.encode()).hexdigest()}, start_at=start, end_at=end,
            oos=True, costs_included=True,
            evidence={'expectancy_net_r': 0.12, 'max_drawdown_r': 2.0,
                      'profit_factor': 1.4, 'trade_count': 100, 'regime': regime,
                      'cost_evidence': cost_evidence()},
        )
    report = rank_registered_strategy_fleet(registry, [('registered-alpha', '1.0')])
    assert report['ranked_count'] == 1
    assert report['candidates'][0]['regime_coverage'] == sorted(regimes)
    assert report['execution_enabled'] is False


def test_registry_adapter_does_not_invent_missing_regime_labels(tmp_path):
    from atlas.research.strategy_registry import StrategyRegistry
    from atlas.research.strategy_fleet import rank_registered_strategy_fleet
    registry = StrategyRegistry(tmp_path / 'strategy-registry.sqlite3')
    registry.register('unknown-regime', '1.0', {'rule': 'immutable'})
    for index in range(3):
        registry.record_evaluation(
            evaluation_id=f'eval-{index}', strategy_id='unknown-regime', version='1.0',
            dataset_manifest={'sha256': hashlib.sha256(f'dataset-{index}'.encode()).hexdigest()},
            start_at=f'2026-02-0{index + 1}T00:00:00Z',
            end_at=f'2026-02-0{index + 2}T00:00:00Z', oos=True, costs_included=True,
            evidence={'expectancy_net_r': 0.12, 'max_drawdown_r': 2.0,
                      'profit_factor': 1.4, 'trade_count': 100,
                      'cost_evidence': cost_evidence()},
        )
    report = rank_registered_strategy_fleet(registry, [('unknown-regime', '1.0')])
    assert report['ranked_count'] == 0
    assert report['candidates'][0]['regime_coverage'] == []
    assert any('regime coverage' in reason for reason in report['candidates'][0]['reasons'])


def test_missing_or_mixed_venue_cost_evidence_is_not_counted():
    c = candidate('no-cost-proof')
    c['evaluations'][0]['cost_evidence'] = None
    c['evaluations'][1]['cost_evidence']['spread_venue'] = 'bybit'
    report = rank_strategy_fleet([c])
    assert report['candidates'][0]['evaluation_count'] == 1
    assert report['candidates'][0]['status'] == 'INELIGIBLE'
