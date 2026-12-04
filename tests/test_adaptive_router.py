import pytest
from atlas.analysis.adaptive_router import route_market_regime


def test_trending_routes_trend_research_only():
    result = route_market_regime("TRENDING_UP", confidence=0.8, volatility="NORMAL")
    assert result.route == "TREND_RESEARCH"
    assert result.allowed_strategy_families == ("TREND",)
    assert "MEAN_REVERSION" in result.blocked_strategy_families
    assert result.advisory_only


def test_high_volatility_blocks_strategy_routing_even_when_trending():
    result = route_market_regime("TRENDING_DOWN", confidence=0.9, volatility="HIGH")
    assert result.route == "RISK_FILTER_ONLY"
    assert not result.allowed_strategy_families


def test_compression_is_watch_only_not_breakout_prediction():
    result = route_market_regime("VOLATILITY_COMPRESSION", confidence=0.8, volatility="NORMAL")
    assert result.route == "BREAKOUT_WATCH"
    assert result.status == "WATCH"


def test_low_confidence_abstains():
    result = route_market_regime("RANGE_OR_UNCLEAR", confidence=0.39, volatility="NORMAL")
    assert result.route == "NO_ROUTE"
    assert result.status == "BLOCKED"


def test_unknown_regime_fails_closed():
    result = route_market_regime("NEW_REGIME", confidence=0.8, volatility="NORMAL")
    assert result.route == "NO_ROUTE"
    assert result.status == "BLOCKED"


@pytest.mark.parametrize("confidence", [-0.1, 1.1, float("nan"), True])
def test_invalid_confidence_rejected(confidence):
    with pytest.raises(ValueError):
        route_market_regime("TRENDING_UP", confidence=confidence, volatility="NORMAL")


def test_invalid_volatility_rejected():
    with pytest.raises(ValueError):
        route_market_regime("TRENDING_UP", confidence=0.8, volatility="UNKNOWN")
