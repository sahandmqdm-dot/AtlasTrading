from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.chief_intelligence import EXPECTED_SPECIALISTS, build_chief_decision
from atlas.trading.futures_risk import FuturesRiskReport
from atlas.trading.models import Direction


def make_inputs(now=None, *, side=Direction.LONG, reward=4.0, include_all=True):
    now = now or datetime.now(UTC)
    names = sorted(EXPECTED_SPECIALISTS)
    if not include_all:
        names.pop()
    results = tuple(
        AgentResult(name, SignalSide.LONG, 0.75, True, False, ("independent evidence",))
        for name in names
    )
    final_side = side.value
    consensus = AgentResult("orchestrator", SignalSide(final_side), 0.8, True, False, ())
    entry = 100.0
    stop = 98.0 if side == Direction.LONG else 102.0
    target = entry + reward if side == Direction.LONG else entry - reward
    signal = SimpleNamespace(
        direction=side,
        valid=True,
        confidence=0.82,
        entry_price=entry,
        stop_loss=stop,
        take_profit=target,
    )
    long_plan = SimpleNamespace(
        entry=entry,
        stop_loss=stop,
        take_profit_2=target,
        quantity=1.0,
        notional=100.0,
        risk_quote=2.0,
    )
    short_plan = SimpleNamespace(
        entry=entry,
        stop_loss=stop,
        take_profit_2=target,
        quantity=1.0,
        notional=100.0,
        risk_quote=2.0,
    )
    scenarios = SimpleNamespace(
        setup_status="READY",
        candidate=side,
        long=long_plan,
        short=short_plan,
    )
    final = SimpleNamespace(
        status="DECIDED",
        side=final_side,
        confidence=0.78,
        evidence_for=("trend supports direction",),
        evidence_against=("funding is mildly adverse",),
    )
    scan = SimpleNamespace(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        data_quality=SimpleNamespace(allowed=True),
        agent_results=results,
        consensus=consensus,
        final_decision=final,
        directional_signal=signal,
        scenarios=scenarios,
    )
    report = FuturesRiskReport(
        True,
        "NORMAL",
        "BTC-USDT-SWAP",
        100.0,
        90.0,
        10.0,
        100.0,
        0.005,
        "okx tiers",
        ("within limits",),
        side,
        "okx",
        now,
        30,
        now,
        900,
    )
    mark = {
        "symbol": "BTC-USDT-SWAP",
        "mark_price": 100.0,
        "timestamp": now.isoformat(),
        "source": "okx",
    }
    return scan, report, mark, now


def test_chief_intelligence_issues_paper_candidate_only_after_all_gates():
    scan, report, mark, now = make_inputs()
    decision = build_chief_decision(scan, report, mark, now=now)
    assert decision.recommendation == "BUY"
    assert decision.status == "PAPER_CANDIDATE"
    assert decision.direction == "LONG"
    assert decision.entry == 100.0
    assert decision.stop_loss == 98.0
    assert decision.take_profit == 104.0
    assert decision.reward_risk_net_estimate >= 1.5
    assert decision.quantity == 1.0
    assert decision.execution_authorization == "NONE"
    assert decision.expires_at == now + timedelta(minutes=15)
    assert "NOT a calibrated probability" in decision.confidence_scope


def test_chief_intelligence_maps_short_to_sell():
    scan, report, mark, now = make_inputs(side=Direction.SHORT)
    decision = build_chief_decision(scan, report, mark, now=now)
    assert decision.recommendation == "SELL"
    assert decision.direction == "SHORT"


def test_chief_intelligence_blocks_incomplete_specialist_roster():
    scan, report, mark, now = make_inputs(include_all=False)
    decision = build_chief_decision(scan, report, mark, now=now)
    assert decision.recommendation == "NO_TRADE"
    assert any("15-specialist" in reason for reason in decision.blockers)


def test_chief_intelligence_blocks_stale_risk_snapshot():
    scan, report, mark, now = make_inputs()
    stale = now - timedelta(seconds=60)
    report = FuturesRiskReport(
        report.allowed,
        report.status,
        report.symbol,
        report.mark_price,
        report.liquidation_price,
        report.liquidation_distance_pct,
        report.notional,
        report.maintenance_margin_rate,
        report.tier_source,
        report.reasons,
        report.direction,
        report.mark_price_source,
        stale,
        30,
        now,
        900,
    )
    decision = build_chief_decision(scan, report, mark, now=now)
    assert decision.recommendation == "NO_TRADE"
    assert any("stale" in reason.lower() for reason in decision.blockers)


def test_chief_intelligence_blocks_low_net_reward_risk_after_costs():
    scan, report, mark, now = make_inputs(reward=2.0)
    decision = build_chief_decision(scan, report, mark, now=now)
    assert decision.recommendation == "NO_TRADE"
    assert any("Net reward/risk" in reason for reason in decision.blockers)


def test_chief_intelligence_never_uses_naive_clock():
    scan, report, mark, _ = make_inputs()
    import pytest

    with pytest.raises(ValueError, match="timezone-aware"):
        build_chief_decision(scan, report, mark, now=datetime(2026, 1, 1))


def test_chief_intelligence_blocks_stale_exchange_risk_tiers():
    scan, report, mark, now = make_inputs()
    stale_tier = now - timedelta(minutes=16)
    report = FuturesRiskReport(
        report.allowed,
        report.status,
        report.symbol,
        report.mark_price,
        report.liquidation_price,
        report.liquidation_distance_pct,
        report.notional,
        report.maintenance_margin_rate,
        report.tier_source,
        report.reasons,
        report.direction,
        report.mark_price_source,
        report.mark_fetched_at,
        report.max_mark_age_seconds,
        stale_tier,
        900,
    )
    decision = build_chief_decision(scan, report, mark, now=now)
    assert decision.recommendation == "NO_TRADE"
    assert any(
        "risk-tier" in reason.lower() and "stale" in reason.lower() for reason in decision.blockers
    )


def test_chief_intelligence_blocks_inconsistent_scenario_bracket():
    scan, report, mark, now = make_inputs()
    scan.scenarios.long.take_profit_2 = 106.0
    decision = build_chief_decision(scan, report, mark, now=now)
    assert decision.recommendation == "NO_TRADE"
    assert any("take profit" in reason.lower() for reason in decision.blockers)


def test_mobile_chief_integration_uses_only_validated_mark_and_exchange_tier():
    from atlas.analysis.chief_integration import evaluate_mobile_chief

    scan, _, _, now = make_inputs()
    tier = {
        "min_notional": 0.0,
        "max_notional": 1000.0,
        "maintenance_margin_rate": 0.005,
        "max_leverage": 50.0,
        "maintenance_margin_deduction": 0.0,
        "source": "bybit_public_risk_limit",
    }
    decision, report, mark = evaluate_mobile_chief(
        scan,
        risk_validated=True,
        mark_price=100.0,
        mark_timestamp=now,
        risk_tiers=[tier],
        risk_tiers_fetched_at=now,
        symbol=scan.symbol,
        now=now,
    )
    assert report is not None and report.allowed is True
    assert mark == {
        "symbol": scan.symbol,
        "mark_price": 100.0,
        "timestamp": now.isoformat(),
        "source": "bybit",
    }
    assert decision.status == "PAPER_CANDIDATE"
    assert decision.recommendation == "BUY"
    assert decision.execution_authorization == "NONE"


def test_mobile_chief_integration_blocks_unverified_mark_or_missing_risk_tier():
    from atlas.analysis.chief_integration import evaluate_mobile_chief

    scan, _, _, now = make_inputs()
    decision, report, mark = evaluate_mobile_chief(
        scan,
        risk_validated=False,
        mark_price=100.0,
        mark_timestamp=now,
        risk_tiers=[],
        risk_tiers_fetched_at=None,
        symbol=scan.symbol,
        now=now,
    )
    assert report is None and mark is None
    assert decision.recommendation == "NO_TRADE"
    assert decision.status == "BLOCKED"
    assert any("mark-price" in blocker.lower() for blocker in decision.blockers)
