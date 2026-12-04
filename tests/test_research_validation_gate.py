import pytest
from atlas.research.research_validation_gate import evaluate_research_validation


def _base(**overrides):
    data = dict(
        trade_returns_r=[0.2, 0.1, -0.05, 0.15] * 30,
        window_returns_r=[1.0, 0.5, 0.2, 0.3, 0.1],
        candidate_period_returns={
            'candidate_a': [0.02, 0.01, 0.03, 0.02, 0.01, 0.02, 0.03, 0.01],
            'candidate_b': [0.01, 0.02, 0.01, 0.03, 0.02, 0.01, 0.02, 0.03],
        },
        costs_included=True, cost_model_id='fees+slippage+funding-v1',
        dataset_integrity=dict(hash_verified=True, dataset_hash='a' * 64, chronological=True, duplicates_absent=True,
                               gaps_assessed=True, leakage_check_passed=True),
        holdout=dict(untouched=True, evaluated_once=True, passed=True,
                     start='2025-01-01T00:00:00Z', end='2025-02-01T00:00:00Z',
                     timeframe='15m', split_version='v1'),
        holdout_spec={'dataset_hash': 'a' * 64, 'start': '2025-01-01T00:00:00Z',
                      'end': '2025-02-01T00:00:00Z', 'timeframe': '15m', 'split_version': 'v1'},
        regime_robustness=dict(assessed=True, passed=True),
        min_trades=100, max_pbo=1.0,
    )
    data.update(overrides)
    return evaluate_research_validation(**data)


def test_complete_evidence_only_validates_for_paper_and_never_authorizes_execution():
    report = _base()
    assert report.status == 'VALIDATED_FOR_PAPER'
    assert report.live_execution_authorized is False
    assert report.paper_execution_authorized is False
    assert report.selection_bias['method'] == 'CSCV'


def test_missing_holdout_or_pbo_fails_closed():
    report = _base(candidate_period_returns=None, holdout=None)
    assert report.status == 'INSUFFICIENT_EVIDENCE'
    assert any('PBO' in reason for reason in report.reasons)
    assert any('holdout' in reason.lower() for reason in report.reasons)


def test_failed_holdout_is_rejected_even_when_other_layers_pass():
    report = _base(holdout=dict(untouched=True, evaluated_once=True, passed=False))
    assert report.status == 'REJECTED'
    assert 'Untouched holdout failed' in report.reasons


def test_failed_regime_or_dataset_proof_cannot_pass():
    report = _base(regime_robustness=dict(assessed=True, passed=False))
    assert report.status == 'REJECTED'
    incomplete = _base(dataset_integrity={})
    assert incomplete.status == 'INSUFFICIENT_EVIDENCE'


def test_invalid_pbo_threshold_rejected():
    with pytest.raises(ValueError):
        _base(max_pbo=1.5)


def test_gate_can_persist_validation_against_completed_registry(tmp_path):
    from atlas.research.experiment_integrity import ExperimentIdentity
    from atlas.research.experiment_registry import ExperimentRegistry
    identity = ExperimentIdentity(
        model_version='m1', strategy_version='s1', dataset_id='BTC-15m',
        dataset_hash='a' * 64, feature_version='f1', parameters={'p': 1},
        validation_method='walk_forward', cost_model='fees-slippage-funding-v1',
    )
    registry = ExperimentRegistry(tmp_path / 'registry.sqlite3')
    registry.register(identity)
    holdout_spec = {'dataset_hash': 'a' * 64, 'start': '2025-01-01T00:00:00Z',
                    'end': '2025-02-01T00:00:00Z', 'timeframe': '15m', 'split_version': 'v1'}
    registry.reserve_holdout(identity.fingerprint, holdout_spec)
    registry.complete(identity.fingerprint, {'net_pnl': 10.0})
    report = _base(experiment_registry=registry, experiment_fingerprint=identity.fingerprint,
                   holdout_spec=holdout_spec)
    assert report.audit_id
    assert registry.validation_audits(identity.fingerprint)[0]['report']['status'] == report.status


def test_gate_requires_all_registry_audit_arguments_together():
    with pytest.raises(ValueError):
        _base(experiment_fingerprint='a' * 64)


def test_gate_rejects_missing_or_mismatched_canonical_holdout_spec():
    missing = _base(holdout_spec=None)
    assert missing.status == 'INSUFFICIENT_EVIDENCE'
    assert any('Canonical holdout specification missing' in reason for reason in missing.reasons)
    mismatched = _base(holdout_spec={'dataset_hash': 'b' * 64, 'start': '2025-01-01T00:00:00Z',
                                     'end': '2025-02-01T00:00:00Z', 'timeframe': '15m', 'split_version': 'v1'})
    assert mismatched.status == 'INSUFFICIENT_EVIDENCE'
    assert any('does not match dataset evidence' in reason for reason in mismatched.reasons)
