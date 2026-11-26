from atlas.agents.base import SignalSide
from atlas.agents.specialists import (
    RiskManagementAgent,
    TechnicalAnalysisAgent,
    VolatilityAgent,
    build_default_agents,
)


def test_default_roster_contains_fifteen_unique_agents():
    agents = build_default_agents()
    assert len(agents) == 15
    assert len({agent.name for agent in agents}) == 15


def test_agents_hold_when_required_evidence_is_missing():
    for agent in build_default_agents():
        result = agent.analyze({})
        assert result.side == SignalSide.HOLD
        assert result.eligible is False


def test_technical_agent_detects_oversold_rsi():
    result = TechnicalAnalysisAgent().analyze({"rsi": 25})
    assert result.side == SignalSide.LONG
    assert result.eligible is True


def test_risk_agent_vetoes_when_approval_is_missing():
    result = RiskManagementAgent().analyze({})
    assert result.veto is True
    assert result.eligible is False


def test_portfolio_agent_never_reads_or_vetoes_on_wallet_balance():
    agent = build_default_agents()[-1]
    empty = agent.analyze({})
    huge_wallet = agent.analyze(
        {
            "wallet_balance": 1_000_000_000,
            "account_equity": 1_000_000_000,
            "available_balance": 1_000_000_000,
        }
    )
    empty_wallet = agent.analyze(
        {
            "wallet_balance": 0,
            "account_equity": 0,
            "available_balance": 0,
        }
    )

    assert empty == huge_wallet == empty_wallet
    assert empty.veto is False
    assert empty.side == SignalSide.HOLD


def test_volatility_agent_vetoes_extreme_volatility():
    result = VolatilityAgent().analyze({"atr_pct": 8.0, "max_atr_pct": 5.0})
    assert result.veto is True
    assert result.side == SignalSide.HOLD
