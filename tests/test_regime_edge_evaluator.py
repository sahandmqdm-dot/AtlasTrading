import pytest
from datetime import datetime, timedelta, timezone
from atlas.research.regime_edge_evaluator import RegimeTradeObservation, evaluate_regime_edge


def sample(regime, count, pnl=1.0):
    offset = {'TREND': 0, 'RANGE': 40, 'HIGH_VOLATILITY': 80}.get(regime, 120)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=offset)
    return [RegimeTradeObservation((base + timedelta(days=i)).isoformat(), regime, pnl if i%2==0 else -pnl/2, 100.0) for i in range(count)]


def test_per_regime_metrics_and_sample_gate():
    rows = sample('TREND', 30) + sample('RANGE', 30) + sample('HIGH_VOLATILITY', 30)
    report = evaluate_regime_edge(rows, minimum_samples=30)
    assert report.status == 'RESEARCH_READY'
    assert report.total_samples == 90
    assert len(report.regimes) == 3
    assert all(r.sufficient_sample and r.win_rate_pct == 50 for r in report.regimes)
    assert report.live_execution_authorized is False



def test_missing_or_undersampled_regime_fails_closed():
    report = evaluate_regime_edge(sample('TREND', 8), minimum_samples=10)
    assert report.status == 'INSUFFICIENT_EVIDENCE'
    assert len(report.reasons) == 3



def test_rejects_bad_observation_values():
    with pytest.raises(ValueError):
        evaluate_regime_edge([RegimeTradeObservation('t', 'TREND', float('nan'), 100)])
    with pytest.raises(ValueError):
        evaluate_regime_edge([RegimeTradeObservation('t', 'TREND', 1, 0)])
    with pytest.raises(ValueError):
        evaluate_regime_edge([], minimum_samples=True)


def test_duplicate_timestamps_and_naive_time_rejected():
    duplicate = [RegimeTradeObservation('2026-01-01T00:00:00+00:00', 'TREND', 1, 100), RegimeTradeObservation('2026-01-01T00:00:00+00:00', 'RANGE', -1, 100)]
    with pytest.raises(ValueError, match='duplicate'):
        evaluate_regime_edge(duplicate)
    with pytest.raises(ValueError, match='timezone-aware'):
        evaluate_regime_edge([RegimeTradeObservation('2026-01-01T00:00:00', 'TREND', 1, 100)])
