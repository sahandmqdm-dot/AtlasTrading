from atlas.operations.friday import (
    TaskStatus,
    build_research_workflow,
    build_trade_memory,
    summarize_attribution,
    summarize_trade_journal,
    unavailable_macro_snapshot,
)


def test_workflow_blocks_risk_and_paper_gate_when_dependencies_missing():
    plan = build_research_workflow(
        symbol=" btcusdt ",
        timeframe="15m",
        has_market_data=True,
        has_specialist_consensus=True,
        has_risk_report=False,
        has_validation=False,
        kill_switch_tripped=False,
    )
    tasks = {task.task_id: task for task in plan.tasks}
    assert plan.symbol == "BTCUSDT"
    assert plan.paper_only
    assert tasks["specialist_consensus"].status == TaskStatus.READY
    assert tasks["risk_assessment"].status == TaskStatus.BLOCKED
    assert tasks["paper_gate"].status == TaskStatus.BLOCKED
    assert tasks["strategy_validation"].status == TaskStatus.RESEARCH_ONLY


def test_workflow_kill_switch_blocks_paper_gate_even_with_other_inputs():
    plan = build_research_workflow(
        symbol="ETHUSDT",
        timeframe="1h",
        has_market_data=True,
        has_specialist_consensus=True,
        has_risk_report=True,
        has_validation=True,
        kill_switch_tripped=True,
    )
    task = next(item for item in plan.tasks if item.task_id == "paper_gate")
    assert task.status == TaskStatus.BLOCKED
    assert "Kill switch" in task.reason


def test_macro_snapshot_is_unknown_without_real_provider():
    snapshot = unavailable_macro_snapshot()
    assert snapshot.status == "UNKNOWN"
    assert snapshot.events == ()
    assert snapshot.source is None


def test_journal_analytics_use_closed_valid_net_pnl_and_fees():
    rows = [
        {"id": 2, "status": "CLOSED", "pnl": -4.0, "fees": 0.5},
        {"id": 1, "status": "CLOSED", "pnl": 12.0, "fees": 1.0},
        {"status": "OPEN", "pnl": None, "fees": 0.0},
        {"status": "CLOSED", "pnl": "bad", "fees": 0.0},
    ]
    result = summarize_trade_journal(rows)
    assert result.closed_trades == 2
    assert result.win_rate == 0.5
    assert result.net_pnl == 8.0
    assert result.total_fees == 1.5
    assert result.expectancy == 4.0
    assert result.profit_factor == 3.0
    assert result.average_win == 12.0
    assert result.average_loss == -4.0
    assert 0.039 < result.max_drawdown_pct < 0.041


def test_empty_journal_returns_zero_metrics():
    result = summarize_trade_journal([])
    assert result.closed_trades == 0
    assert result.win_rate == result.expectancy == result.profit_factor == 0.0


def test_trade_memory_breaks_down_closed_trades_without_fabricating_missing_fields():
    rows = [
        {
            "id": 1,
            "status": "CLOSED",
            "symbol": "BTCUSDT",
            "timeframe": "15m",
            "direction": "LONG",
            "pnl": 5.0,
            "fees": 0.2,
        },
        {
            "id": 2,
            "status": "CLOSED",
            "symbol": "BTCUSDT",
            "timeframe": "15m",
            "direction": "LONG",
            "pnl": -2.0,
            "fees": 0.1,
        },
        {
            "id": 3,
            "status": "CLOSED",
            "symbol": "ETHUSDT",
            "timeframe": "1h",
            "direction": "SHORT",
            "pnl": 3.0,
            "fees": 0.3,
        },
        {
            "id": 4,
            "status": "OPEN",
            "symbol": "ETHUSDT",
            "timeframe": "1h",
            "direction": "SHORT",
            "pnl": None,
        },
        {"id": 5, "status": "CLOSED", "symbol": "UNKNOWN", "pnl": "bad", "fees": 0},
    ]
    memory = build_trade_memory(rows)
    assert memory.total_closed_trades == 3
    btc = next(bucket for bucket in memory.by_symbol if bucket.key == "BTCUSDT")
    assert btc.closed_trades == 2
    assert btc.net_pnl == 3.0
    assert btc.win_rate == 0.5
    assert btc.expectancy == 1.5
    assert abs(btc.total_fees - 0.3) < 1e-12
    assert next(bucket for bucket in memory.by_direction if bucket.key == "SHORT").net_pnl == 3.0
    assert "attribution unavailable" in memory.attribution_scope


def test_attribution_analytics_group_closed_pnl_by_entry_regime_strategy_and_votes():
    rows = [
        {
            "status": "CLOSED",
            "pnl": 4.0,
            "attribution": {
                "market_regime": "trend",
                "strategy_candidate": "breakout",
                "specialists": [
                    {"agent": "trend_agent", "side": "LONG"},
                    {"agent": "mean_agent", "side": "HOLD"},
                ],
            },
        },
        {
            "status": "CLOSED",
            "pnl": -2.0,
            "attribution": {
                "market_regime": "trend",
                "strategy_candidate": "breakout",
                "specialists": [{"agent": "trend_agent", "side": "SHORT"}],
            },
        },
        {"status": "OPEN", "pnl": None, "attribution": {"market_regime": "trend"}},
        {"status": "CLOSED", "pnl": "bad", "attribution": {"market_regime": "trend"}},
        {"status": "CLOSED", "pnl": 99.0},
    ]
    buckets = summarize_attribution(rows)
    trend = next(
        bucket for bucket in buckets if bucket.category == "REGIME" and bucket.key == "trend"
    )
    strategy = next(
        bucket for bucket in buckets if bucket.category == "STRATEGY" and bucket.key == "breakout"
    )
    agent = next(
        bucket
        for bucket in buckets
        if bucket.category == "SPECIALIST" and bucket.key == "trend_agent"
    )
    assert trend.closed_trades == strategy.closed_trades == agent.closed_trades == 2
    assert trend.net_pnl == strategy.net_pnl == agent.net_pnl == 2.0
    assert trend.win_rate == 0.5
    assert agent.expectancy == 1.0
