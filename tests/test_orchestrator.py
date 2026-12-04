from decimal import Decimal
from datetime import datetime, timezone, timedelta
from atlas.market_data.base import OHLCV
from atlas.research.orchestrator import _dataset_manifest
from atlas.research.strategy_registry import StrategyRegistry


def candles(n=5):
    start=datetime(2025,1,1,tzinfo=timezone.utc)
    return [OHLCV(start+timedelta(hours=i),Decimal('100'),Decimal('101'),Decimal('99'),Decimal('100'),Decimal('10'),'BTCUSDT','1h','test') for i in range(n)]

def test_manifest_fingerprint_deterministic_and_sensitive(tmp_path):
    a=candles(); b=candles()
    assert _dataset_manifest(a)['sha256']==_dataset_manifest(b)['sha256']
    b[0]=OHLCV(b[0].timestamp,Decimal('100'),Decimal('102'),Decimal('99'),Decimal('100'),Decimal('10'),'BTCUSDT','1h','test')
    assert _dataset_manifest(a)['sha256']!=_dataset_manifest(b)['sha256']

def test_registry_provenance_fields_roundtrip(tmp_path):
    reg=StrategyRegistry(tmp_path/'registry.db'); reg.register('s','1',{'x':1})
    reg.record_evaluation(evaluation_id='e',strategy_id='s',version='1',dataset_manifest={'sha256':'abc'},
        start_at='2025-01-01T00:00:00Z',end_at='2025-01-02T00:00:00Z',oos=True,costs_included=True,evidence={'gate':'INSUFFICIENT_EVIDENCE'})
    item=reg.list_evaluations('s','1')[0]
    assert item['evidence']['gate']=='INSUFFICIENT_EVIDENCE' and item['oos'] and item['costs_included']

def test_pipeline_wires_oos_gate_and_registry(monkeypatch, tmp_path):
    import atlas.research.orchestrator as module
    trades=[{'net_r':0.2,'outcome':'WIN'} for _ in range(120)]
    fake={'fold_count':3,'trades':trades,'folds':[{'net_r':1.0,'test_start':'2025-01-02T00:00:00+00:00','test_end':'2025-01-03T00:00:00+00:00','regime_summary':{'TRENDING_UP':{'trades':10}}}, {'net_r':1.0,'test_start':'2025-01-04T00:00:00+00:00','test_end':'2025-01-05T00:00:00+00:00','regime_summary':{'TRENDING_DOWN':{'trades':10}}}, {'net_r':1.0,'test_start':'2025-01-06T00:00:00+00:00','test_end':'2025-01-07T00:00:00+00:00','regime_summary':{'RANGE':{'trades':10}}}], 'assumptions':{'fee_bps_per_side':5,'slippage_bps_per_side':2,'funding_estimate_bps_per_8h':1}}
    monkeypatch.setattr(module,'validate_oos',lambda rows,**kwargs:fake)
    reg=StrategyRegistry(tmp_path/'registry.db')
    result=module.run_research_pipeline(candles(),registry=reg,strategy_id='test-strategy',version='1',evaluation_id='pipeline-1',strategy_config={'alpha':1},evidence_kwargs={'min_trades':100,'min_profit_factor':1.2,'max_drawdown_r':10})
    assert result['evidence_gate'].status=='PAPER_RESEARCH_READY'
    assert result['recorded'] and result['registry_record']['status']=='RECORDED_RESEARCH_ONLY'
    assert result['execution_enabled'] is False
    assert len(reg.list_evaluations('test-strategy','1'))==1
    assert reg.list_evaluations('test-strategy','1')[0]['evidence']['regime_coverage'] == ['RANGE', 'TRENDING_DOWN', 'TRENDING_UP']
