from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.backtesting.walk_forward import run_walk_forward
from atlas.market_data.base import OHLCV
from atlas.research.experiment_integrity import ExperimentIdentity
from atlas.research.experiment_registry import ExperimentRegistry


def candles(count=80):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for i in range(count):
        price = 100 + i * 0.1
        rows.append(OHLCV(
            start + timedelta(minutes=15 * i), Decimal(str(price - 0.1)),
            Decimal(str(price + 0.3)), Decimal(str(price - 0.3)),
            Decimal(str(price)), Decimal('1000'), 'BTCUSDT', '15m', 'test',
        ))
    return rows


def identity():
    return ExperimentIdentity(
        model_version='atlas-v6', strategy_version='wf-test',
        dataset_id='BTC-15m-test', dataset_hash='b' * 64,
        feature_version='fv1',
        parameters={'search_space': {'atr_multiple_stop': [1.5, 1.8, 2.2], 'reward_risk': [1.5, 2, 2.5]}},
        validation_method='rolling_walk_forward', cost_model='fee-slippage-v1',
    )


def test_walk_forward_attaches_fingerprint_and_persists_oos_windows(tmp_path):
    experiment = identity()
    registry = ExperimentRegistry(tmp_path / 'registry.sqlite3')
    result = run_walk_forward(
        candles(), train_size=60, test_size=10, parameters=None,
        experiment_identity=experiment, experiment_registry=registry,
    )
    record = registry.get(experiment.fingerprint)
    assert result.aggregate.experiment_fingerprint == experiment.fingerprint
    assert record.status == 'COMPLETED'
    assert record.result['validation'] == 'walk_forward'
    assert record.result['window_count'] == len(result.windows)
    assert len(record.result['windows']) == len(result.windows)
    fold_hashes = [window.fold_fingerprint for window in result.windows]
    assert all(isinstance(value, str) and len(value) == 64 for value in fold_hashes)
    assert len(set(fold_hashes)) == len(fold_hashes)
    assert [row['fold_fingerprint'] for row in record.result['windows']] == fold_hashes
    assert all(window.result.experiment_fingerprint == experiment.fingerprint for window in result.windows)


def test_walk_forward_registry_requires_identity(tmp_path):
    import pytest

    registry = ExperimentRegistry(tmp_path / 'registry.sqlite3')
    with pytest.raises(ValueError):
        run_walk_forward(candles(), train_size=60, test_size=10, experiment_registry=registry)


def test_walk_forward_rejects_timestamp_gaps(tmp_path):
    import pytest
    rows = candles()
    for i in range(65, len(rows)):
        c = rows[i]
        rows[i] = OHLCV(c.timestamp + timedelta(minutes=15), c.open, c.high, c.low, c.close, c.volume, c.symbol, c.timeframe, c.source)
    with pytest.raises(ValueError, match="gaps|aligned"):
        run_walk_forward(rows, train_size=60, test_size=10)

def test_walk_forward_requires_timezone_aware_timestamps():
    import pytest
    rows = candles()
    c = rows[0]
    rows[0] = OHLCV(c.timestamp.replace(tzinfo=None), c.open, c.high, c.low, c.close, c.volume, c.symbol, c.timeframe, c.source)
    with pytest.raises(ValueError, match="timezone-aware"):
        run_walk_forward(rows, train_size=60, test_size=10)


def test_walk_forward_purge_embargo_excludes_boundary_rows_and_records_settings():
    result = run_walk_forward(candles(110), train_size=60, test_size=10, purge_bars=2, embargo_bars=3)
    assert result.purge_bars == 2
    assert result.embargo_bars == 3
    assert result.windows
    window = result.windows[0]
    assert window.purge_bars == 2 and window.embargo_bars == 3
    train_end = datetime.fromisoformat(window.train_end)
    test_start = datetime.fromisoformat(window.test_start)
    assert (test_start - train_end).total_seconds() == 6 * 15 * 60


def test_walk_forward_fold_fingerprint_changes_with_purge_embargo():
    rows = candles(110)
    a = run_walk_forward(rows, train_size=60, test_size=10)
    b = run_walk_forward(rows, train_size=60, test_size=10, purge_bars=1)
    assert a.windows[0].fold_fingerprint != b.windows[0].fold_fingerprint


def test_walk_forward_rejects_invalid_purge_embargo_values():
    import pytest
    for kw in ({"purge_bars": -1}, {"embargo_bars": -1}, {"purge_bars": True}, {"embargo_bars": 1.2}):
        with pytest.raises(ValueError):
            run_walk_forward(candles(80), train_size=60, test_size=10, **kw)
