import pytest
from atlas.research.experiment_integrity import ExperimentIdentity
from atlas.research.experiment_registry import ExperimentRegistry


@pytest.fixture
def identity():
    return ExperimentIdentity(
        model_version='atlas-v6', strategy_version='s1', dataset_id='BTC-15m',
        dataset_hash='a' * 64, feature_version='f1', parameters={'rsi': 14},
        validation_method='walk_forward', cost_model='fees-slippage-funding-v1',
    )


def test_register_is_idempotent_and_preserves_input_snapshot(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    first = registry.register(identity)
    second = registry.register(identity)
    assert first.fingerprint == second.fingerprint == identity.fingerprint
    assert first.status == second.status == 'REGISTERED'
    assert registry.get(identity.fingerprint).identity['parameters'] == {'rsi': 14}


def test_completed_experiment_is_immutable(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    record = registry.register(identity)
    completed = registry.complete(record.fingerprint, {'net_pnl': 12.5, 'trades': 42})
    assert completed.status == 'COMPLETED'
    assert registry.complete(record.fingerprint, {'net_pnl': 12.5, 'trades': 42}) == completed
    with pytest.raises(ValueError):
        registry.complete(record.fingerprint, {'net_pnl': -1})


def test_unknown_and_invalid_registry_operations_rejected(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    with pytest.raises(KeyError):
        registry.complete(identity.fingerprint, {'net_pnl': 1})
    with pytest.raises(ValueError):
        registry.list(limit=True)
    with pytest.raises(ValueError):
        registry.list(status='LIVE')


def test_registry_orders_and_filters_records(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    registry.register(identity)
    registry.complete(identity.fingerprint, {'net_pnl': 1})
    assert len(registry.list(status='COMPLETED')) == 1
    assert registry.list(status='REGISTERED') == ()


def _holdout_spec():
    return {'dataset_hash': 'a' * 64, 'start': '2025-01-01T00:00:00Z',
            'end': '2025-02-01T00:00:00Z', 'timeframe': '15m', 'split_version': 'v1'}


def _report():
    return {'status': 'VALIDATED_FOR_PAPER', 'dataset': {'dataset_hash': 'a' * 64},
            'holdout': {'start': '2025-01-01T00:00:00Z', 'end': '2025-02-01T00:00:00Z',
                        'timeframe': '15m', 'split_version': 'v1'},
            'live_execution_authorized': False, 'paper_execution_authorized': False}


def test_validation_audit_requires_completed_experiment_and_matching_dataset(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    registry.register(identity)
    report = _report()
    with pytest.raises(ValueError):
        registry.record_validation(identity.fingerprint, _holdout_spec(), report)
    registry.reserve_holdout(identity.fingerprint, _holdout_spec())
    with pytest.raises(ValueError, match='only completed'):
        registry.record_validation(identity.fingerprint, _holdout_spec(), report)
    registry.complete(identity.fingerprint, {'net_pnl': 5.0})
    wrong = {**report, 'dataset': {'dataset_hash': 'b' * 64}}
    with pytest.raises(ValueError):
        registry.record_validation(identity.fingerprint, _holdout_spec(), wrong)


def test_validation_audit_is_append_only_and_holdout_is_single_use(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    registry.register(identity)
    spec = _holdout_spec()
    reservation = registry.reserve_holdout(identity.fingerprint, spec)
    assert registry.get_holdout_reservation(reservation['holdout_id'])['experiment_fingerprint'] == identity.fingerprint
    registry.complete(identity.fingerprint, {'net_pnl': 5.0})
    report = _report()
    audit = registry.record_validation(identity.fingerprint, spec, report)
    assert audit['report'] == report
    assert registry.validation_audits(identity.fingerprint)[0]['audit_id'] == audit['audit_id']
    with pytest.raises(ValueError, match='already been consumed'):
        registry.record_validation(identity.fingerprint, spec, report)
    changed = {**report, 'status': 'REJECTED'}
    with pytest.raises(ValueError):
        registry.record_validation(identity.fingerprint, spec, changed)


def test_validation_audit_rejects_execution_authorization_and_invalid_report(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    registry.register(identity)
    registry.complete(identity.fingerprint, {'net_pnl': 5.0})
    report = _report()
    report['live_execution_authorized'] = True
    with pytest.raises(ValueError):
        registry.record_validation(identity.fingerprint, _holdout_spec(), report)


def test_holdout_id_is_canonical_and_timezone_equivalent(tmp_path, identity):
    first = _holdout_spec()
    second = {**first, 'start': '2025-01-01T01:00:00+01:00', 'end': '2025-02-01T01:00:00+01:00', 'timeframe': '15M'}
    assert ExperimentRegistry.canonical_holdout_id(first) == ExperimentRegistry.canonical_holdout_id(second)
    changed = {**first, 'end': '2025-02-02T00:00:00Z'}
    assert ExperimentRegistry.canonical_holdout_id(first) != ExperimentRegistry.canonical_holdout_id(changed)
    with pytest.raises(ValueError):
        ExperimentRegistry.canonical_holdout_id({**first, 'start': '2025-01-01T00:00:00'})


def test_validation_rejects_mismatched_holdout_metadata(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    registry.register(identity)
    registry.reserve_holdout(identity.fingerprint, _holdout_spec())
    registry.complete(identity.fingerprint, {'net_pnl': 1.0})
    report = _report()
    report['holdout']['end'] = '2025-02-02T00:00:00Z'
    with pytest.raises(ValueError, match='does not match'):
        registry.record_validation(identity.fingerprint, _holdout_spec(), report)


def test_holdout_reservation_rejects_overlapping_intervals_across_experiments(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    registry.register(identity)
    other = ExperimentIdentity(
        model_version='m2', strategy_version='s2', dataset_id='BTC-15m',
        dataset_hash='a' * 64, feature_version='f1', parameters={'p': 2},
        validation_method='walk_forward', cost_model='fees-slippage-funding-v1',
    )
    registry.register(other)
    first = _holdout_spec()
    registry.reserve_holdout(identity.fingerprint, first)
    overlap = {**first, 'start': '2025-01-15T00:00:00Z', 'end': '2025-02-15T00:00:00Z', 'split_version': 'v2'}
    with pytest.raises(ValueError, match='overlaps'):
        registry.reserve_holdout(other.fingerprint, overlap)
    adjacent = {**first, 'start': '2025-02-01T00:00:00Z', 'end': '2025-03-01T00:00:00Z'}
    registry.reserve_holdout(other.fingerprint, adjacent)


def test_holdout_reservation_is_atomic_and_requires_registered_experiment(tmp_path, identity):
    registry = ExperimentRegistry(tmp_path / 'experiments.sqlite3')
    with pytest.raises(KeyError):
        registry.reserve_holdout(identity.fingerprint, _holdout_spec())
    registry.register(identity)
    reservation = registry.reserve_holdout(identity.fingerprint, _holdout_spec())
    assert reservation['holdout_id'] == registry.canonical_holdout_id(_holdout_spec())
