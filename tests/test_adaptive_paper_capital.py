import pytest
import hashlib
from atlas.agents.adaptive_paper_capital import advise_adaptive_paper_capital


def bot(**overrides):
    row = {
        "bot_id": "bot_a", "strategy_id": "strat_a", "strategy_version": "1.0",
        "allocation_policy": {"capital_quote": 1000},
        "performance": {"trades": 40, "net_pnl": 25, "profit_factor": 1.3,
                        "max_drawdown_abs": 8, "fees": 2, "funding_paid_net": 1},
        "open_positions": 0, "mark_to_market": None,
    }
    row.update(overrides)
    return row


def edge_report(score=70):
    cost = {
        "schema_version": 1, "complete": True, "same_venue": True, "venue_id": "bitget",
        "evaluation_count": 30, "funding_model": "realized_exchange_settlements",
        "spread_model": "timestamped_order_book_half_spread",
        "evaluation_ids": [f"eval-{i}" for i in range(30)],
        "dataset_fingerprints": [hashlib.sha256(f"dataset-{i}".encode()).hexdigest() for i in range(30)],
        "fee_bps_per_side_max": 5.0, "slippage_bps_per_side_max": 2.0,
    }
    return {"status": "RESEARCH_ONLY", "execution_enabled": False, "advisory_only": True,
            "candidates": [{"strategy_id": "strat_a", "version": "1.0", "status": "RANKED",
                "score": score, "evaluation_count": 30, "cost_evidence": cost,
                "regime_coverage": ["TRENDING_UP", "RANGE", "VOLATILITY_EXPANSION"],
                "expectancy_net_r_mean": .2, "profit_factor_mean_capped": 1.3,
                "positive_evaluation_pct": 70, "drawdown_r_mean": 4}]}


def test_valid_evidence_only_scales_down_existing_cap():
    result = advise_adaptive_paper_capital([bot()], {"strat_a@1.0": edge_report()})
    item = result["recommendations"][0]
    assert result["status"] == "ADVISORY_READY"
    assert item["recommended_capital_quote"] == 700
    assert item["recommended_capital_quote"] <= item["configured_capital_quote"]
    assert result["persisted"] is False and result["live_trading_enabled"] is False


def test_missing_edge_or_strategy_version_fails_closed_to_zero():
    result = advise_adaptive_paper_capital([bot(strategy_version=None)], {})
    item = result["recommendations"][0]
    assert result["status"] == "BLOCKED_NO_ELIGIBLE_BOTS"
    assert item["recommended_capital_quote"] == 0
    assert "IMMUTABLE_STRATEGY_IDENTITY_MISSING" in item["reasons"]


def test_open_positions_freeze_capital_changes_even_with_fresh_marks():
    result = advise_adaptive_paper_capital([bot(open_positions=1, mark_to_market={"marks_fresh": True})],
                                           {"strat_a@1.0": edge_report()})
    item = result["recommendations"][0]
    assert item["recommended_capital_quote"] == 0
    assert "CAPITAL_CHANGE_FROZEN_WHILE_POSITIONS_OPEN" in item["reasons"]


def test_incomplete_costs_or_ledger_integrity_blocks():
    bad = bot(performance={"trades": 40, "net_pnl": 25, "profit_factor": 1.3,
                           "max_drawdown_abs": 8, "fees": None, "funding_paid_net": 1})
    result = advise_adaptive_paper_capital([bad], {"strat_a@1.0": edge_report()}, ledger_integrity="UNREGISTERED_BOT_IDS")
    assert result["recommendations"][0]["recommended_capital_quote"] == 0
    assert "LEDGER_INTEGRITY_NOT_OK" in result["recommendations"][0]["reasons"]
    assert "COST_DATA_INCOMPLETE" in result["recommendations"][0]["reasons"]


def test_invalid_minimum_trade_threshold_rejected():
    with pytest.raises(ValueError):
        advise_adaptive_paper_capital([], {}, minimum_closed_trades=True)


def test_non_positive_score_blocks_even_if_edge_gate_claims_ranked():
    result = advise_adaptive_paper_capital([bot()], {"strat_a@1.0": edge_report(score=0)})
    item = result["recommendations"][0]
    assert item["status"] == "BLOCKED"
    assert item["recommended_capital_quote"] == 0
    assert "EDGE_SCORE_NOT_POSITIVE_OR_MISSING" in item["reasons"]


def test_malformed_edge_candidates_fail_closed_without_crashing():
    report = edge_report()
    report["candidates"] = None
    result = advise_adaptive_paper_capital([bot()], {"strat_a@1.0": report})
    assert result["recommendations"][0]["recommended_capital_quote"] == 0


def test_edge_evidence_cannot_be_bound_by_bot_id_only():
    result = advise_adaptive_paper_capital([bot()], {"bot_a": edge_report()})
    item = result["recommendations"][0]
    assert item["recommended_capital_quote"] == 0
    assert "EDGE_COSTED_OOS_EDGE_REPORT_MISSING" in item["reasons"]


def test_strategy_identity_binding_exposes_deterministic_fingerprint():
    result = advise_adaptive_paper_capital([bot()], {"strat_a": {"1.0": edge_report()}})
    item = result["recommendations"][0]
    assert item["edge_gate_status"] == "EDGE_VALIDATED"
    assert item["evidence_binding_key"] == "strat_a@1.0"
    assert len(item["evidence_fingerprint_sha256"]) == 64
