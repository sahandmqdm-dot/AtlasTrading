from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from atlas.market_data.futures_quality import evaluate_futures_data_quality


def _gate(now, **overrides):
    args = dict(
        core_valid=True,
        market_context={"funding_rate": 0.0001, "ema_fast": 101.0},
        required_derivatives_fields=("funding_rate",),
        required_strategy_fields=("ema_fast",),
        mark_price=D("100"),
        mark_source_timestamp=now - timedelta(seconds=1),
        mark_received_timestamp=now,
        symbol="BTCUSDT",
        expected_symbol="BTCUSDT",
        now=now,
    )
    args.update(overrides)
    return evaluate_futures_data_quality(**args)


def test_all_four_futures_quality_layers_pass():
    now = datetime.now(timezone.utc)
    report = _gate(now)
    assert report.can_analyze
    assert report.can_size_risk


def test_core_data_failure_blocks_analysis_and_risk():
    now = datetime.now(timezone.utc)
    report = _gate(now, core_valid=False)
    assert not report.can_analyze
    assert not report.can_size_risk


def test_missing_required_derivatives_data_blocks_strategy():
    now = datetime.now(timezone.utc)
    report = _gate(now, market_context={})
    assert not report.derivatives_valid
    assert not report.can_analyze


def test_missing_strategy_input_blocks_analysis():
    now = datetime.now(timezone.utc)
    report = _gate(now, market_context={"funding_rate": 0.0001})
    assert not report.strategy_valid
    assert not report.can_analyze


def test_invalid_mark_blocks_risk_but_not_valid_market_analysis():
    now = datetime.now(timezone.utc)
    report = _gate(now, mark_price=None)
    assert report.can_analyze
    assert not report.can_size_risk
