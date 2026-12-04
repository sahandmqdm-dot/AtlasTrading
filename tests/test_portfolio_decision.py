import pytest

from atlas.research.portfolio_decision import build_research_portfolio_decision


@pytest.fixture
def reports():
    return {
        "fleet": {
            "candidates": [
                {"strategy_id": "trend", "version": "v1", "status": "RANKED",
                 "score": 8.0, "expectancy_net_r_mean": 0.25, "drawdown_r_mean": 1.0},
                {"strategy_id": "range", "version": "v2", "status": "RANKED",
                 "score": 6.0, "expectancy_net_r_mean": 0.18, "drawdown_r_mean": 0.8},
            ],
            "advisory_only": True, "execution_enabled": False,
        },
        "protection": {
            "status": "NORMAL", "reasons": [], "advisory_only": True,
            "execution_enabled": False,
        },
        "correlation": {
            "high_correlation_pairs": [], "warnings": [],
            "advisory_only": True, "execution_enabled": False,
        },
        "stress": {
            "total_stress_loss_pct": 4.0, "advisory_only": True,
            "execution_enabled": False,
        },
    }


def run(reports, **overrides):
    args = {
        "fleet_report": reports["fleet"],
        "capital_protection_report": reports["protection"],
        "correlation_report": reports["correlation"],
        "stress_report": reports["stress"],
    }
    args.update(overrides)
    return build_research_portfolio_decision(**args)


def test_clear_verdict_allocates_only_research_weights(reports):
    result = run(reports, risk_budget_pct=1.5, max_strategy_weight_pct=80)
    assert result["risk_verdict"]["status"] == "RESEARCH_CLEAR"
    assert result["allocation_permitted"] is True
    assert result["allocation"]["allocated_pct"] == pytest.approx(1.5)
    assert result["allocation"]["correlation_penalty"].startswith("strength divided")
    assert result["execution_enabled"] is False
    assert result["live_trading_authorized"] is False


def test_missing_correlation_or_stress_blocks_allocation(reports):
    result = run(reports, correlation_report=None)
    assert result["risk_verdict"]["status"] == "CAUTION"
    assert result["allocation_permitted"] is False
    assert result["allocation"]["allocations"] == []
    assert result["allocation"]["allocated_pct"] == 0


def test_high_correlation_blocks_allocation(reports):
    reports["correlation"]["high_correlation_pairs"] = [
        {"strategy_a": "trend@v1", "strategy_b": "range@v2", "correlation": 0.95}
    ]
    result = run(reports)
    assert result["risk_verdict"]["status"] == "CAUTION"
    assert result["allocation"]["allocations"] == []


def test_capital_protection_stop_overrides_positive_fleet(reports):
    reports["protection"]["status"] = "STOP_RESEARCH_ALLOCATION"
    result = run(reports)
    assert result["risk_verdict"]["status"] == "STOP_RESEARCH_ALLOCATION"
    assert result["allocation_permitted"] is False
    assert result["allocation"]["allocated_pct"] == 0


def test_reduce_risk_does_not_allocate_under_strict_clear_policy(reports):
    reports["protection"]["status"] = "REDUCE_RISK"
    result = run(reports)
    assert result["risk_verdict"]["status"] == "REDUCE_RESEARCH_RISK"
    assert result["allocation"]["allocations"] == []


def test_invalid_budget_rejected(reports):
    with pytest.raises(ValueError):
        run(reports, risk_budget_pct=float("nan"))
    with pytest.raises(ValueError):
        run(reports, max_strategy_weight_pct=0)
