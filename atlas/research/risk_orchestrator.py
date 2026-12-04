"""Unified advisory risk verdict for Atlas research modules; no execution authority."""
from __future__ import annotations
from math import isfinite

_ALLOWED_PROTECTION = {'NORMAL', 'REDUCE_RISK', 'STOP_RESEARCH_ALLOCATION'}


def _report(value, name):
    if not isinstance(value, dict):
        raise ValueError(f'{name} must be a dict report')
    if value.get('execution_enabled') is True:
        raise ValueError(f'{name} must not enable execution')
    return value



def orchestrate_research_risk(*, fleet_report, capital_protection_report, correlation_report=None, stress_report=None, max_stress_loss_pct=10.0, high_correlation_threshold=0.8):
    """Fuse report-level risk flags. Missing optional diagnostics cause caution, not clearance.

    This is a conservative reporting layer; it does not calculate trading permissions.
    """
    fleet = _report(fleet_report, 'fleet_report')
    protection = _report(capital_protection_report, 'capital_protection_report')
    if not isinstance(fleet.get('candidates'), list):
        raise ValueError('fleet candidates list required')
    pstatus = protection.get('status')
    if pstatus not in _ALLOWED_PROTECTION:
        raise ValueError('capital protection status invalid')
    if isinstance(max_stress_loss_pct, bool) or not isinstance(max_stress_loss_pct, (int, float)) or not isfinite(float(max_stress_loss_pct)) or not 0 <= max_stress_loss_pct <= 100:
        raise ValueError('max_stress_loss_pct must be finite in [0,100]')
    if isinstance(high_correlation_threshold, bool) or not isinstance(high_correlation_threshold, (int, float)) or not isfinite(float(high_correlation_threshold)) or not 0 < high_correlation_threshold <= 1:
        raise ValueError('high_correlation_threshold must be finite in (0,1]')
    warnings, reasons, informational = [], [], []
    ranked = [c for c in fleet['candidates'] if isinstance(c, dict) and c.get('status') == 'RANKED']
    if not ranked:
        reasons.append('No research-fleet candidates passed ranking gates.')
    if fleet.get('advisory_only') is not True or protection.get('advisory_only') is not True:
        warnings.append('One or more upstream reports lack explicit advisory-only provenance.')
    if pstatus == 'STOP_RESEARCH_ALLOCATION':
        reasons.extend(protection.get('reasons', []) or ['Capital protection hard threshold reached.'])
    elif pstatus == 'REDUCE_RISK':
        warnings.extend(protection.get('reasons', []) or ['Capital protection recommends reducing research allocation.'])
    corr = None
    if correlation_report is None:
        warnings.append('Correlation report missing; diversification risk is not assessed.')
    else:
        corr = _report(correlation_report, 'correlation_report')
        pairs = corr.get('high_correlation_pairs')
        if not isinstance(pairs, list):
            warnings.append('Correlation report has invalid pair list; correlation checks unavailable.')
        else:
            for pair in pairs:
                if not isinstance(pair, dict):
                    continue
                val = pair.get('correlation')
                if isinstance(val, (int, float)) and not isinstance(val, bool) and isfinite(float(val)) and val >= high_correlation_threshold:
                    warnings.append(f"High correlation detected: {pair.get('strategy_a')} / {pair.get('strategy_b')} ({val:.3f}).")
        if corr.get('warnings'):
            for message in corr['warnings']:
                message = str(message)
                # 'No high-correlation pairs' is a descriptive finding, not a risk alert.
                if message.startswith('No high-correlation pairs detected'):
                    informational.append(message)
                else:
                    warnings.append(message)
        if corr.get('advisory_only') is not True:
            warnings.append('Correlation report advisory provenance missing.')
    stress_loss = None
    if stress_report is None:
        warnings.append('Stress report missing; scenario loss not assessed.')
    else:
        stress = _report(stress_report, 'stress_report')
        stress_loss = stress.get('total_stress_loss_pct')
        if stress_loss is None and isinstance(stress.get('scenario_results'), list):
            losses = [s.get('loss_pct') for s in stress['scenario_results'] if isinstance(s, dict) and isinstance(s.get('loss_pct'), (int, float)) and not isinstance(s.get('loss_pct'), bool) and isfinite(float(s['loss_pct']))]
            stress_loss = max(losses, default=None)
        if stress_loss is None or isinstance(stress_loss, bool) or not isinstance(stress_loss, (int, float)) or not isfinite(float(stress_loss)) or not 0 <= stress_loss <= 100:
            warnings.append('Stress report has no valid bounded loss metric.')
            stress_loss = None
        elif stress_loss >= max_stress_loss_pct:
            warnings.append(f'Stress loss {stress_loss:.2f}% meets/exceeds configured caution threshold {max_stress_loss_pct:.2f}%.')
        if stress.get('advisory_only') is not True:
            warnings.append('Stress report advisory provenance missing.')
    # Fail-closed verdict hierarchy.
    if pstatus == 'STOP_RESEARCH_ALLOCATION':
        status = 'STOP_RESEARCH_ALLOCATION'
    elif not ranked:
        status = 'INSUFFICIENT_DATA'
    elif stress_report is None or correlation_report is None or stress_loss is None:
        status = 'CAUTION'
    elif pstatus == 'REDUCE_RISK' or warnings:
        status = 'REDUCE_RESEARCH_RISK' if pstatus == 'REDUCE_RISK' else 'CAUTION'
    else:
        status = 'RESEARCH_CLEAR'
    if status != 'RESEARCH_CLEAR' and not reasons:
        reasons.append('Risk verdict is not clear; research allocation should remain conservative.')
    return {'status': status, 'ranked_strategy_count': len(ranked), 'capital_protection_status': pstatus,
            'stress_loss_pct': stress_loss, 'thresholds': {'max_stress_loss_pct': float(max_stress_loss_pct), 'high_correlation_threshold': float(high_correlation_threshold)},
            'reasons': reasons, 'warnings': warnings, 'informational': informational, 'advisory_only': True, 'execution_enabled': False,
            'live_trading_authorized': False, 'risk_budget_decision_is_operational': False}
