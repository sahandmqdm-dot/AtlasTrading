"""Research-only end-to-end OOS evaluation, evidence gating, and registry recording."""
from __future__ import annotations
from hashlib import sha256
from math import isfinite
import json
from datetime import datetime
from atlas.research.oos_validation import validate_oos
from atlas.research.evidence_gate import evaluate_strategy_evidence
from atlas.research.strategy_registry import EvidenceIntegrityError


def _dataset_manifest(candles):
    rows=[]
    for c in sorted(candles,key=lambda x:x.timestamp):
        ts=c.timestamp.isoformat()
        rows.append([ts,str(c.open),str(c.high),str(c.low),str(c.close),str(c.volume),c.symbol,c.timeframe,c.source])
    raw=json.dumps(rows,separators=(',',':'),ensure_ascii=False,allow_nan=False)
    digest=sha256(raw.encode()).hexdigest()
    return {'sha256':digest,'row_count':len(rows),'symbol':rows[0][6] if rows else None,
            'timeframe':rows[0][7] if rows else None,'source':rows[0][8] if rows else None,
            'first_timestamp':rows[0][0] if rows else None,'last_timestamp':rows[-1][0] if rows else None}

def run_research_pipeline(candles, *, registry, strategy_id, version, evaluation_id,
                         strategy_config, validate_kwargs=None, evidence_kwargs=None):
    """Runs OOS validation, applies evidence gate, and records provenance.


    Returns a research report; it never creates orders or enables execution.
    """
    rows=list(candles)
    if len(rows)<2: raise EvidenceIntegrityError('At least two candles are required')
    manifest=_dataset_manifest(rows)
    validate_kwargs=dict(validate_kwargs or {})
    evidence_kwargs=dict(evidence_kwargs or {})
    costs=validate_kwargs.get('fee_bps',5)+validate_kwargs.get('slippage_bps',2)+validate_kwargs.get('funding_bps_per_8h',1)
    if costs<0: raise EvidenceIntegrityError('Negative cost assumptions are not allowed')
    registry.register(strategy_id,version,strategy_config)
    oos=validate_oos(rows,**validate_kwargs)
    trade_returns=[t['net_r'] for t in oos.get('trades',[]) if t.get('outcome') not in ('AMBIGUOUS',)]
    windows=[f['net_r'] for f in oos.get('folds',[]) if f.get('net_r') is not None]
    gate=evaluate_strategy_evidence(trade_returns_r=trade_returns,window_returns_r=windows,
        costs_included=bool(oos.get('assumptions',{}).get('fee_bps_per_side') is not None and
            oos.get('assumptions',{}).get('slippage_bps_per_side') is not None and
            oos.get('assumptions',{}).get('funding_estimate_bps_per_8h') is not None),
        **evidence_kwargs)
    # Recording is provenance-only, regardless of evidence status. Fail closed if costs absent.
    cost_model_present=bool(oos.get('assumptions',{}).get('fee_bps_per_side') is not None and
        oos.get('assumptions',{}).get('slippage_bps_per_side') is not None and
        oos.get('assumptions',{}).get('funding_estimate_bps_per_8h') is not None)
    recorded=None
    if cost_model_present and oos.get('fold_count',0)>0:
        start=min(f['test_start'] for f in oos['folds']); end=max(f['test_end'] for f in oos['folds'])
        recorded=registry.record_evaluation(evaluation_id=evaluation_id,strategy_id=strategy_id,version=version,
            dataset_manifest=manifest,start_at=start,end_at=end,oos=True,costs_included=True,
            evidence={'gate_status':gate.status,'reasons':list(gate.reasons),'trade_count':gate.trade_count,
                'expectancy_net_r':gate.net_expectancy_r,'profit_factor':gate.profit_factor if gate.profit_factor is None or isfinite(gate.profit_factor) else 'Infinity',
                'max_drawdown_r':gate.max_drawdown_r,'positive_windows_pct':gate.positive_windows_pct,
                'fold_count':oos['fold_count'],'dataset_fingerprint':manifest['sha256'],
                'regime_coverage':sorted({regime for fold in oos.get('folds',[])
                    for regime in (fold.get('regime_summary') or {})
                    if isinstance(regime,str) and regime != 'UNKNOWN'})})
    return {'status':'RESEARCH_ONLY','evaluation_id':evaluation_id,'strategy_id':strategy_id,'version':version,
        'dataset_manifest':manifest,'oos_validation':oos,'evidence_gate':gate,
        'registry_record':recorded,'recorded':recorded is not None,'advisory_only':True,
        'execution_enabled':False,'created_at':datetime.now().astimezone().isoformat()}
