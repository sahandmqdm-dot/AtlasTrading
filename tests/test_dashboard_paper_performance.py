import pytest
from atlas.ui.paper_performance import build_paper_performance_summary


def _bot(*, realized="12.5", floating="2.5", fresh=True, open_count=1):
    return {
        "allocation_policy": {"capital_quote": "1000"},
        "performance": {"net_pnl": realized, "fees": "1.2",
                       "funding_paid_net": "0.3", "trades": 4},
        "open_positions": open_count,
        "mark_to_market": {
            "unrealized_net_pnl": floating,
            "open_count": open_count,
            "marks_fresh": fresh,
        },
    }


def test_aggregates_only_complete_fresh_paper_metrics():
    result = build_paper_performance_summary([_bot()])
    assert result["status"] == "AVAILABLE_NOT_VALIDATED"
    assert result["allocated_capital"] == "1000"
    assert result["realized_net_pnl"] == "12.5"
    assert result["open_mtm_net_pnl"] == "2.5"
    assert result["combined_pnl_before_open_exit_costs"] == "15.0"
    assert result["fees_paid"] == "1.2"
    assert result["funding_paid_net"] == "0.3"
    assert result["closed_trades"] == 4
    assert result["profitability_validation"] == "NOT_VALIDATED"
    assert result["live_trading_enabled"] is False


def test_stale_mark_blocks_open_and_combined_mtm():
    result = build_paper_performance_summary([_bot(fresh=False)])
    assert result["status"] == "STALE_OR_MISSING_MARKS"
    assert result["realized_net_pnl"] == "12.5"
    assert result["open_mtm_net_pnl"] is None
    assert result["combined_pnl_before_open_exit_costs"] is None
    assert result["marks_fresh"] is False


def test_missing_cost_or_performance_data_is_not_fabricated_as_zero():
    bot = _bot()
    bot["performance"] = {"net_pnl": "5", "trades": 2}
    result = build_paper_performance_summary([bot])
    assert result["status"] == "INCOMPLETE_COST_DATA"
    assert result["fees_paid"] is None
    assert result["funding_paid_net"] is None


def test_empty_fleet_is_not_profitable_or_zero_capital():
    result = build_paper_performance_summary([])
    assert result["status"] == "NOT_CONFIGURED"
    assert result["allocated_capital"] is None
    assert result["realized_net_pnl"] is None
    assert result["profitability_validation"] == "NOT_VALIDATED"


def test_missing_open_position_count_is_unknown_not_zero():
    bot = _bot()
    bot.pop("open_positions")
    result = build_paper_performance_summary([bot])
    assert result["status"] == "INCOMPLETE_LEDGER"
    assert result["open_positions"] is None
    assert result["open_mtm_net_pnl"] is None
    assert result["combined_pnl_before_open_exit_costs"] is None


def test_fleet_metrics_are_taken_from_chronological_ledger_summary():
    summary = {
        "trades": 3, "wins": 2, "losses": 1, "win_rate": 2 / 3,
        "expectancy": 5 / 3, "profit_factor": 3.0,
        "max_drawdown_abs": 4.0, "max_drawdown_pct_of_peak": 0.2,
    }
    result = build_paper_performance_summary([_bot()], fleet_summary=summary)
    assert result["closed_trades"] == 3
    assert result["wins"] == 2 and result["losses"] == 1
    assert float(result["win_rate"]) == pytest.approx(2 / 3)
    assert float(result["profit_factor"]) == pytest.approx(3.0)
    assert float(result["expectancy_per_trade"]) == pytest.approx(5 / 3)
    assert float(result["max_drawdown_abs"]) == pytest.approx(4.0)
    assert result["risk_adjusted_metrics"] == "UNAVAILABLE_NO_RETURN_TIME_SERIES"


def test_profit_factor_without_losses_is_not_misreported_as_zero():
    summary = {
        "trades": 2, "wins": 2, "losses": 0, "win_rate": 1.0,
        "expectancy": 2.0, "profit_factor": float("inf"),
        "max_drawdown_abs": 0.0, "max_drawdown_pct_of_peak": 0.0,
    }
    result = build_paper_performance_summary([_bot()], fleet_summary=summary)
    assert result["profit_factor"] is None
    assert result["profit_factor_status"] == "NO_LOSSES_IN_SAMPLE"


def test_invalid_fleet_counts_suppress_performance_ratios():
    summary = {
        "trades": 2, "wins": 3, "losses": 0, "win_rate": 1.5,
        "expectancy": 1, "profit_factor": 5,
        "max_drawdown_abs": 0, "max_drawdown_pct_of_peak": 0,
    }
    result = build_paper_performance_summary([_bot()], fleet_summary=summary)
    assert result["win_rate"] is None
    assert result["profit_factor"] is None
    assert result["expectancy_per_trade"] is None


def test_unregistered_ledger_bot_invalidates_fleet_totals():
    summary = {
        "trades": 5, "wins": 3, "losses": 2, "win_rate": 0.6,
        "expectancy": 1.0, "profit_factor": 1.5,
        "max_drawdown_abs": 2.0, "max_drawdown_pct_of_peak": 0.1,
        "integrity_status": "UNREGISTERED_BOT_IDS",
    }
    result = build_paper_performance_summary([_bot()], fleet_summary=summary)
    assert result["status"] == "INCOMPLETE_LEDGER"
    assert result["ledger_integrity"] == "UNREGISTERED_BOT_IDS"
    assert result["allocated_capital"] is None
    assert result["realized_net_pnl"] is None
    assert result["open_positions"] is None
    assert result["closed_trades"] is None
    assert result["profit_factor"] is None
