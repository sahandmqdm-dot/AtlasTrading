import pytest

from atlas.trading.strategy_horizon import (
    StrategyEvidence,
    build_horizon_policy,
    select_strategy,
    timeframe_to_seconds,
)


def evidence(strategy="SCALPING", **overrides):
    values = dict(
        strategy=strategy, regime="TREND", samples=80,
        net_expectancy_r=0.18, lower_confidence_bound_r=0.04,
        max_drawdown_pct=8.0, out_of_sample=True,
        costs_included=True, data_quality_passed=True,
    )
    values.update(overrides)
    return StrategyEvidence(**values)


@pytest.mark.parametrize(("tf", "seconds"), [("1m", 60), ("15m", 900), ("4h", 14400), ("1d", 86400)])
def test_timeframe_parser(tf, seconds):
    assert timeframe_to_seconds(tf) == seconds


@pytest.mark.parametrize("tf", ["0m", "15x", "1.5h", "", "999999d"])
def test_invalid_timeframes_rejected(tf):
    with pytest.raises(ValueError):
        timeframe_to_seconds(tf)


def test_horizon_scales_with_chart_timeframe_and_is_not_eta():
    one_min = build_horizon_policy(strategy="SCALPING", timeframe="1m", regime="TREND", data_quality_passed=True)
    fifteen_min = build_horizon_policy(strategy="SCALPING", timeframe="15m", regime="TREND", data_quality_passed=True)
    assert one_min.expiry_seconds == 8 * 60
    assert fifteen_min.expiry_seconds == 8 * 15 * 60
    assert one_min.eta_calibrated is False
    assert one_min.status == "RESEARCH_POLICY"


def test_data_quality_and_regime_fail_closed():
    blocked = build_horizon_policy(strategy="SCALPING", timeframe="5m", regime="TREND", data_quality_passed=False)
    incompatible = build_horizon_policy(strategy="POSITION", timeframe="1h", regime="RANGE", data_quality_passed=True)
    assert blocked.status == "BLOCKED_DATA_QUALITY"
    assert incompatible.status == "INCOMPATIBLE_REGIME"


def test_extreme_volatility_requires_review():
    policy = build_horizon_policy(strategy="MOMENTUM", timeframe="5m", regime="VOLATILITY_EXPANSION", data_quality_passed=True, volatility_ratio=2.8)
    assert policy.status == "REVIEW_REQUIRED"


@pytest.mark.parametrize(("raw", "expected"), [
    ("strong_trend", "RESEARCH_POLICY"),
    ("trend", "RESEARCH_POLICY"),
    ("breakout", "RESEARCH_POLICY"),
    ("range", "RESEARCH_POLICY"),
    ("volatile_range", "REVIEW_REQUIRED"),
])
def test_actual_atlas_regime_labels_are_normalized(raw, expected):
    policy = build_horizon_policy(
        strategy="MOMENTUM" if raw == "volatile_range" else "SCALPING",
        timeframe="15m", regime=raw, data_quality_passed=True,
        volatility_state="high" if raw == "volatile_range" else "normal",
    )
    assert policy.status == expected


def test_selector_chooses_best_positive_oos_lower_bound():
    result = select_strategy(
        [evidence("SCALPING", lower_confidence_bound_r=0.03), evidence("INTRADAY", lower_confidence_bound_r=0.06)],
        regime="TREND", data_quality_passed=True,
    )
    assert result.status == "RESEARCH_CANDIDATE"
    assert result.strategy == "INTRADAY"


@pytest.mark.parametrize("bad", [
    evidence(out_of_sample=False),
    evidence(costs_included=False),
    evidence(samples=10),
    evidence(net_expectancy_r=-0.1),
    evidence(lower_confidence_bound_r=0.0),
    evidence(max_drawdown_pct=30),
    evidence(regime="RANGE"),
])
def test_selector_rejects_weak_or_mismatched_evidence(bad):
    result = select_strategy([bad], regime="TREND", data_quality_passed=True)
    assert result.status == "WAIT"
    assert result.strategy is None


def test_selector_fails_closed_on_bad_data_or_unknown_regime():
    candidate = evidence()
    assert select_strategy([candidate], regime="TREND", data_quality_passed=False).status == "WAIT"
    assert select_strategy([candidate], regime="UNKNOWN", data_quality_passed=True).status == "WAIT"


def test_selector_rejects_nan_metrics():
    candidate = evidence(net_expectancy_r=float("nan"))
    result = select_strategy([candidate], regime="TREND", data_quality_passed=True)
    assert result.status == "WAIT"
    assert any("non-finite" in reason for reason in result.rejected)
