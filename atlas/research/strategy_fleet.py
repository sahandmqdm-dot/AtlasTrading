"""Evidence-aware, research-only ranking of strategy candidates across market regimes."""
from __future__ import annotations
from math import isfinite
import re

_REQUIRED_REGIMES = {'TRENDING_UP', 'TRENDING_DOWN', 'RANGE', 'VOLATILITY_EXPANSION', 'VOLATILITY_COMPRESSION'}


def _valid_cost_evidence(value):
    """Require explicit, same-venue, non-estimated cost provenance per evaluation."""
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        return False
    venue = value.get("venue_id")
    if not isinstance(venue, str) or not venue.strip():
        return False
    for key in ("market_data_venue", "funding_venue", "spread_venue"):
        if value.get(key) != venue:
            return False
    if value.get("same_venue") is not True:
        return False
    if value.get("funding_model") != "realized_exchange_settlements" or value.get("funding_coverage_complete") is not True:
        return False
    if value.get("spread_model") != "timestamped_order_book_half_spread" or value.get("spread_coverage_eligible") is not True:
        return False
    for key, minimum in (("funding_settlements_count", 1), ("spread_snapshot_count", 2)):
        count = value.get(key)
        if isinstance(count, bool) or not isinstance(count, int) or count < minimum:
            return False
    for key in ("fee_model", "slippage_model"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            return False
    for key in ("fee_bps_per_side", "slippage_bps_per_side"):
        raw = value.get(key)
        if isinstance(raw, bool):
            return False
        try:
            number = float(raw)
        except (TypeError, ValueError, OverflowError):
            return False
        if not isfinite(number) or number < 0:
            return False
    return True


def _sha256_fingerprint(value):
    return isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{64}", value) is not None


def candidates_from_registry(registry, strategy_versions):
    """Adapt immutable Registry records to the fleet ranker without inventing evidence.

    strategy_versions is an iterable of (strategy_id, version) pairs. Missing metrics
    and regime labels remain missing and are rejected by the ranker.
    """
    candidates = []
    for strategy_id, version in strategy_versions:
        evaluations = []
        for item in registry.list_evaluations(strategy_id, version):
            evidence = item.get('evidence')
            if not isinstance(evidence, dict):
                continue
            metrics = {
                'expectancy_net_r': evidence.get('expectancy_net_r'),
                'max_drawdown_r': evidence.get('max_drawdown_r'),
                'profit_factor_net': evidence.get('profit_factor', evidence.get('profit_factor_net')),
                'trade_count': evidence.get('trade_count'),
            }
            evaluations.append({
                'evaluation_id': item.get('evaluation_id'),
                'oos': item.get('oos') is True,
                'costs_included': item.get('costs_included') is True,
                'dataset_fingerprint': item.get('dataset_fingerprint'),
                'cost_evidence': evidence.get('cost_evidence'),
                'regime': evidence.get('regime'),
                'regime_coverage': evidence.get('regime_coverage', []),
                'metrics': metrics,
            })
        candidates.append({'strategy_id': strategy_id, 'version': version, 'evaluations': evaluations})
    return candidates


def rank_registered_strategy_fleet(registry, strategy_versions, *, min_regimes=3,
                                    min_evaluations=3, max_drawdown_r=10.0):
    """Build a research-only fleet report directly from immutable Registry evidence."""
    candidates = candidates_from_registry(registry, strategy_versions)
    return rank_strategy_fleet(candidates, min_regimes=min_regimes,
                               min_evaluations=min_evaluations,
                               max_drawdown_r=max_drawdown_r)


def rank_strategy_fleet(candidates, *, min_regimes=3, min_evaluations=3, max_drawdown_r=10.0):
    """Rank only descriptive OOS evidence. Scores are heuristic, not probabilities."""
    if isinstance(min_regimes, bool) or not isinstance(min_regimes, int) or min_regimes < 1:
        raise ValueError('min_regimes must be positive integer')
    if isinstance(min_evaluations, bool) or not isinstance(min_evaluations, int) or min_evaluations < 1:
        raise ValueError('min_evaluations must be positive integer')
    if isinstance(max_drawdown_r, bool) or not isinstance(max_drawdown_r, (int, float)) or not isfinite(float(max_drawdown_r)) or max_drawdown_r < 0:
        raise ValueError('max_drawdown_r must be finite and non-negative')
    results = []
    seen_ids = set()
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise TypeError('each candidate must be a dict')
        sid, version = candidate.get('strategy_id'), candidate.get('version')
        if not isinstance(sid, str) or not sid.strip() or not isinstance(version, str) or not version.strip():
            raise ValueError('strategy_id and version must be non-empty strings')
        key = (sid, version)
        if key in seen_ids:
            raise ValueError(f'duplicate strategy candidate: {key}')
        seen_ids.add(key)
        evaluations = candidate.get('evaluations', [])
        reasons = []
        if not isinstance(evaluations, list):
            raise ValueError('evaluations must be a list')
        valid, datasets, regimes, evaluation_ids, cost_rows = [], set(), set(), set(), []
        for evaluation in evaluations:
            if not isinstance(evaluation, dict) or evaluation.get('oos') is not True or evaluation.get('costs_included') is not True:
                continue
            dataset = evaluation.get('dataset_fingerprint')
            evaluation_id = evaluation.get('evaluation_id')
            cost_evidence = evaluation.get('cost_evidence')
            if not _sha256_fingerprint(dataset) or dataset in datasets:
                continue
            if not isinstance(evaluation_id, str) or not evaluation_id.strip() or evaluation_id in evaluation_ids:
                continue
            if not _valid_cost_evidence(cost_evidence):
                continue
            if cost_rows and cost_rows[0]["venue_id"] != cost_evidence["venue_id"]:
                continue
            metrics = evaluation.get('metrics', {})
            if not isinstance(metrics, dict):
                continue
            try:
                expectancy = float(metrics['expectancy_net_r'])
                drawdown = float(metrics['max_drawdown_r'])
                profit_factor = float(metrics['profit_factor_net'])
                trade_count = metrics['trade_count']
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if isinstance(trade_count, bool) or not isinstance(trade_count, int) or trade_count < 1:
                continue
            if not all(isfinite(value) for value in (expectancy, drawdown, profit_factor)) or drawdown < 0 or profit_factor < 0:
                continue
            datasets.add(dataset)
            evaluation_ids.add(evaluation_id)
            cost_rows.append(cost_evidence)
            regime = evaluation.get('regime')
            if isinstance(regime, str) and regime in _REQUIRED_REGIMES:
                regimes.add(regime)
            regime_coverage = evaluation.get('regime_coverage', [])
            if isinstance(regime_coverage, list):
                regimes.update(item for item in regime_coverage
                               if isinstance(item, str) and item in _REQUIRED_REGIMES)
            valid.append({'expectancy': expectancy, 'drawdown': drawdown,
                          'pf': profit_factor, 'trades': trade_count})
        expectancy_mean = sum(row['expectancy'] for row in valid) / len(valid) if valid else None
        drawdown_mean = sum(row['drawdown'] for row in valid) / len(valid) if valid else None
        pf_mean = sum(min(row['pf'], 10.0) for row in valid) / len(valid) if valid else None
        positive_pct = 100 * sum(row['expectancy'] > 0 for row in valid) / len(valid) if valid else 0.0
        if len(valid) < min_evaluations:
            reasons.append(f'insufficient independent costed OOS evaluations: {len(valid)}/{min_evaluations}')
        if len(regimes) < min_regimes:
            reasons.append(f'insufficient regime coverage: {len(regimes)}/{min_regimes}')
        if valid and expectancy_mean <= 0:
            reasons.append('mean net expectancy must be positive')
        if valid and pf_mean <= 1.0:
            reasons.append('mean profit factor must exceed 1.0')
        if valid and positive_pct < 60.0:
            reasons.append('positive costed OOS evaluations below 60 percent')
        score = None
        if not reasons and expectancy_mean is not None and drawdown_mean is not None and pf_mean is not None:
            if drawdown_mean > max_drawdown_r:
                reasons.append('average drawdown exceeds configured ceiling')
            else:
                score = max(-100.0, min(100.0, expectancy_mean * 20 + (positive_pct - 50) * 0.4 + (pf_mean - 1) * 8 - drawdown_mean * 2))
        aggregate_cost_evidence = {
            'schema_version': 1,
            'complete': bool(cost_rows) and len(cost_rows) == len(valid),
            'same_venue': len({row['venue_id'] for row in cost_rows}) == 1 if cost_rows else False,
            'venue_id': cost_rows[0]['venue_id'] if cost_rows else None,
            'evaluation_ids': sorted(evaluation_ids),
            'dataset_fingerprints': sorted(datasets),
            'evaluation_count': len(valid),
            'funding_model': 'realized_exchange_settlements' if cost_rows and all(row['funding_model'] == 'realized_exchange_settlements' for row in cost_rows) else None,
            'spread_model': 'timestamped_order_book_half_spread' if cost_rows and all(row['spread_model'] == 'timestamped_order_book_half_spread' for row in cost_rows) else None,
            'fee_bps_per_side_max': max((float(row['fee_bps_per_side']) for row in cost_rows), default=None),
            'slippage_bps_per_side_max': max((float(row['slippage_bps_per_side']) for row in cost_rows), default=None),
        }
        results.append({'strategy_id': sid, 'version': version,
            'cost_evidence': aggregate_cost_evidence,
            'status': 'RANKED' if not reasons else 'INELIGIBLE',
            'score': round(score, 4) if score is not None else None,
            'evaluation_count': len(valid), 'regime_coverage': sorted(regimes),
            'expectancy_net_r_mean': round(expectancy_mean, 5) if expectancy_mean is not None else None,
            'positive_evaluation_pct': round(positive_pct, 2),
            'profit_factor_mean_capped': round(pf_mean, 4) if pf_mean is not None else None,
            'drawdown_r_mean': round(drawdown_mean, 4) if drawdown_mean is not None else None,
            'reasons': reasons, 'advisory_only': True})
    results.sort(key=lambda row: (row['status'] != 'RANKED', -(row['score'] if row['score'] is not None else -1e9), row['strategy_id'], row['version']))
    for index, row in enumerate(results, 1):
        row['rank'] = index if row['status'] == 'RANKED' else None
    return {'status': 'RESEARCH_ONLY', 'ranked_count': sum(row['status'] == 'RANKED' for row in results),
            'candidates': results,
            'score_method': 'bounded heuristic from net expectancy, consistency, capped profit factor, and drawdown; not probability or edge guarantee',
            'execution_enabled': False, 'advisory_only': True}
