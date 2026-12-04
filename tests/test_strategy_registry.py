import pytest
from atlas.research.strategy_registry import StrategyRegistry, RegistryConflictError, EvidenceIntegrityError


def setup(tmp_path):
    reg=StrategyRegistry(tmp_path/'registry.db')
    digest=reg.register('momentum','1.0',{'rsi':14,'ema':20})
    return reg,digest

def record(reg, **kwargs):
    defaults=dict(evaluation_id='run-1',strategy_id='momentum',version='1.0',
        dataset_manifest={'symbol':'ETHUSDT','timeframe':'1h','source':'test','sha256':'datasetA'},
        start_at='2025-01-01T00:00:00Z',end_at='2025-02-01T00:00:00Z',
        oos=True,costs_included=True,evidence={'expectancy_r':0.1,'trades':120})
    defaults.update(kwargs); return reg.record_evaluation(**defaults)

def test_strategy_config_fingerprint_and_immutable_version(tmp_path):
    reg,digest=setup(tmp_path)
    assert len(digest)==64
    assert reg.register('momentum','1.0',{'ema':20,'rsi':14})==digest
    with pytest.raises(RegistryConflictError): reg.register('momentum','1.0',{'rsi':14,'ema':21})
    assert reg.register('momentum','1.1',{'rsi':14,'ema':21})!=digest

def test_records_oos_costed_evaluation_with_dataset_fingerprint(tmp_path):
    reg,_=setup(tmp_path); result=record(reg)
    assert result['status']=='RECORDED_RESEARCH_ONLY' and result['advisory_only']
    assert len(result['dataset_fingerprint'])==64
    assert reg.list_evaluations('momentum','1.0')[0]['evaluation_id']=='run-1'

def test_duplicate_dataset_reuse_blocked_even_with_new_eval_id(tmp_path):
    reg,_=setup(tmp_path); record(reg)
    with pytest.raises(RegistryConflictError): record(reg,evaluation_id='run-2')

def test_rejects_in_sample_missing_cost_and_invalid_dates(tmp_path):
    reg,_=setup(tmp_path)
    with pytest.raises(EvidenceIntegrityError): record(reg,oos=False)
    with pytest.raises(EvidenceIntegrityError): record(reg,costs_included=False)
    with pytest.raises(EvidenceIntegrityError): record(reg,start_at='2025-02-01T00:00:00Z',end_at='2025-01-01T00:00:00Z')
    with pytest.raises(EvidenceIntegrityError): record(reg,start_at='2025-01-01',end_at='2025-02-01T00:00:00Z')

def test_unknown_strategy_and_empty_provenance_rejected(tmp_path):
    reg,_=setup(tmp_path)
    args=dict(evaluation_id='x',strategy_id='missing',version='1',dataset_manifest={'a':1},
        start_at='2025-01-01T00:00:00Z',end_at='2025-02-01T00:00:00Z',oos=True,costs_included=True,evidence={'x':1})
    with pytest.raises(EvidenceIntegrityError): reg.record_evaluation(**args)
    args['strategy_id']='momentum'; args['dataset_manifest']={}
    with pytest.raises(EvidenceIntegrityError): reg.record_evaluation(**args)
