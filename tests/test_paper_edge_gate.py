from types import SimpleNamespace
import hashlib

from atlas.agents.paper_edge_gate import validate_paper_edge


def report(**overrides):
    cost = {
        "schema_version": 1, "complete": True, "same_venue": True, "venue_id": "bitget", "evaluation_count": 30,
        "funding_model": "realized_exchange_settlements",
        "spread_model": "timestamped_order_book_half_spread",
        "evaluation_ids": [f"eval-{i}" for i in range(30)],
        "dataset_fingerprints": [hashlib.sha256(f"dataset-{i}".encode()).hexdigest() for i in range(30)],
        "fee_bps_per_side_max": 5.0, "slippage_bps_per_side_max": 2.0,
    }
    candidate = {
        "strategy_id": "s", "version": "1", "status": "RANKED", "score": 70.0,
        "evaluation_count": 30, "cost_evidence": cost,
        "regime_coverage": ["TRENDING_UP", "RANGE", "VOLATILITY_EXPANSION"],
        "expectancy_net_r_mean": 0.2, "profit_factor_mean_capped": 1.3,
        "positive_evaluation_pct": 66.7, "drawdown_r_mean": 4.0,
    }
    candidate.update(overrides)
    return {"status": "RESEARCH_ONLY", "execution_enabled": False,
            "advisory_only": True, "candidates": [candidate]}


def test_valid_costed_oos_edge_is_paper_ready_only():
    result = validate_paper_edge(SimpleNamespace(strategy_id="s", strategy_version="1"), report())
    assert result["ready"] is True
    assert result["live_execution_authorized"] is False


def test_missing_strategy_identity_fails_closed():
    result = validate_paper_edge(SimpleNamespace(), report())
    assert result["ready"] is False
    assert "STRATEGY_IDENTITY_MISSING" in result["reasons"]


def test_negative_expectancy_and_profit_factor_block():
    result = validate_paper_edge(SimpleNamespace(strategy_id="s", strategy_version="1"),
                                 report(expectancy_net_r_mean=-0.01, profit_factor_mean_capped=0.99))
    assert "NET_EXPECTANCY_NOT_POSITIVE" in result["reasons"]
    assert "NET_PROFIT_FACTOR_NOT_ABOVE_ONE" in result["reasons"]


def test_insufficient_evaluations_and_regimes_block():
    result = validate_paper_edge(SimpleNamespace(strategy_id="s", strategy_version="1"),
                                 report(evaluation_count=29, regime_coverage=["RANGE"]))
    assert "INSUFFICIENT_INDEPENDENT_COSTED_OOS_EVALUATIONS" in result["reasons"]
    assert "INSUFFICIENT_REGIME_COVERAGE" in result["reasons"]
    assert result["minimum_evaluations"] == 30


def test_report_cannot_claim_execution_authority():
    data = report()
    data["execution_enabled"] = True
    result = validate_paper_edge(SimpleNamespace(strategy_id="s", strategy_version="1"), data)
    assert result["ready"] is False
    assert "EDGE_REPORT_SCOPE_INVALID" in result["reasons"]


def test_malformed_regime_values_and_boolean_counts_fail_closed():
    decision = SimpleNamespace(strategy_id='s', strategy_version='1')
    malformed = report(evaluation_count=True, regime_coverage=[['not-hashable'], 'RANGE'])
    result = validate_paper_edge(decision, malformed)
    assert result['ready'] is False
    assert 'INSUFFICIENT_INDEPENDENT_COSTED_OOS_EVALUATIONS' in result['reasons']
    assert 'INSUFFICIENT_REGIME_COVERAGE' in result['reasons']


def test_non_finite_edge_metrics_fail_closed():
    decision = SimpleNamespace(strategy_id='s', strategy_version='1')
    result = validate_paper_edge(decision, report(expectancy_net_r_mean=float('nan')))
    assert result['ready'] is False
    assert 'NET_EXPECTANCY_NOT_POSITIVE' in result['reasons']


def test_invalid_gate_thresholds_raise_instead_of_silently_disabling_checks():
    import pytest
    decision = SimpleNamespace(strategy_id='s', strategy_version='1')
    with pytest.raises(ValueError):
        validate_paper_edge(decision, report(), minimum_evaluations=True)
    with pytest.raises(ValueError):
        validate_paper_edge(decision, report(), maximum_drawdown_r=float('inf'))


def test_edge_gate_rejects_missing_or_incomplete_cost_provenance():
    decision = SimpleNamespace(strategy_id="s", strategy_version="1")
    data = report()
    data["candidates"][0]["cost_evidence"]["funding_model"] = "estimated_bps_per_8h"
    result = validate_paper_edge(decision, data)
    assert result["ready"] is False
    assert "REALIZED_FUNDING_EVIDENCE_MISSING" in result["reasons"]

    data = report()
    data["candidates"][0]["cost_evidence"]["dataset_fingerprints"] = ["not-a-sha256"]
    result = validate_paper_edge(decision, data)
    assert result["ready"] is False
    assert "INSUFFICIENT_UNIQUE_COSTED_DATASETS" in result["reasons"]


def test_edge_gate_rejects_duplicate_evaluation_ids():
    decision = SimpleNamespace(strategy_id="s", strategy_version="1")
    data = report()
    data["candidates"][0]["cost_evidence"]["evaluation_ids"][1] = "eval-0"
    result = validate_paper_edge(decision, data)
    assert result["ready"] is False
    assert "INSUFFICIENT_UNIQUE_COSTED_EVALUATION_IDS" in result["reasons"]
