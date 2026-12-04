from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.backtesting.engine import BacktestResult, EquityPoint, _equity_point, run_backtest
from atlas.market_data.base import OHLCV
from atlas.trading.models import RiskParameters


def test_equity_point_tracks_peak_and_drawdown():
    point = _equity_point(datetime(2026, 1, 1, tzinfo=UTC), 90, -10, 0, 1, 0, 100)
    assert point.equity == 90
    assert point.peak_equity == 100
    assert point.drawdown_pct == pytest.approx(10.0)


def test_backtest_result_equity_curve_is_backward_compatible():
    result = BacktestResult((), 0, 0, 0, 0, 0, 0, 0, 0)
    assert result.equity_curve == ()


def test_run_backtest_emits_equity_curve_snapshots():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    candles = []
    for i in range(80):
        price = Decimal("100") + Decimal(i) * Decimal("0.3")
        candles.append(
            OHLCV(
                start + timedelta(hours=i),
                price,
                price + Decimal("0.2"),
                price - Decimal("0.2"),
                price,
                Decimal("10"),
                "BTCUSDT",
                "1h",
                "test",
            )
        )
    result = run_backtest(candles)
    assert len(result.equity_curve) > 0
    assert all(isinstance(point, EquityPoint) for point in result.equity_curve)
    assert all(point.equity > 0 and 0 <= point.drawdown_pct <= 100 for point in result.equity_curve)
    assert result.max_drawdown_pct >= max(point.drawdown_pct for point in result.equity_curve)
    assert result.equity_curve[-1].timestamp == candles[-1].timestamp.isoformat()


def test_run_backtest_attaches_experiment_fingerprint_when_requested():
    from atlas.research.experiment_integrity import ExperimentIdentity

    start = datetime(2026, 1, 1, tzinfo=UTC)
    candles = []
    for i in range(80):
        price = 100 + i * 0.1
        candles.append(OHLCV(
            start + timedelta(minutes=15 * i), Decimal(str(price - 0.1)),
            Decimal(str(price + 0.3)), Decimal(str(price - 0.3)),
            Decimal(str(price)), Decimal("1000"), "BTCUSDT", "15m", "test",
        ))
    identity = ExperimentIdentity(
        model_version="test-model", strategy_version="test-strategy",
        dataset_id="BTC-15m-test", dataset_hash="a" * 64,
        feature_version="features-v1", parameters={"stop": 1.8, "risk_parameters": __import__("dataclasses").asdict(RiskParameters())},
        validation_method="walk-forward", cost_model="fee-slippage-v1",
    )
    result = run_backtest(candles, experiment_identity=identity)
    assert result.experiment_fingerprint == identity.fingerprint


def test_run_backtest_registers_completed_experiment(tmp_path):
    from atlas.research.experiment_integrity import ExperimentIdentity
    from atlas.research.experiment_registry import ExperimentRegistry

    start = datetime(2026, 1, 1, tzinfo=UTC)
    candles = []
    for i in range(80):
        price = 100 + i * 0.1
        candles.append(OHLCV(
            start + timedelta(minutes=15 * i), Decimal(str(price - 0.1)),
            Decimal(str(price + 0.3)), Decimal(str(price - 0.3)),
            Decimal(str(price)), Decimal("1000"), "BTCUSDT", "15m", "test",
        ))
    params = RiskParameters()
    identity = ExperimentIdentity(
        model_version="test-model", strategy_version="test-strategy",
        dataset_id="BTC-15m-test", dataset_hash="a" * 64,
        feature_version="features-v1",
        parameters={"risk_parameters": __import__("dataclasses").asdict(params)},
        validation_method="walk-forward", cost_model="fee-slippage-v1",
    )
    registry = ExperimentRegistry(tmp_path / "experiments.sqlite3")
    result = run_backtest(candles, parameters=params, experiment_identity=identity, experiment_registry=registry)
    record = registry.get(identity.fingerprint)
    assert result.experiment_fingerprint == identity.fingerprint
    assert record.status == "COMPLETED"
    assert record.result["trade_count"] == result.trade_count


def test_registry_requires_experiment_identity():
    from atlas.research.experiment_registry import ExperimentRegistry

    with pytest.raises(ValueError):
        run_backtest([], experiment_registry=ExperimentRegistry(":memory:"))
