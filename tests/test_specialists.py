from atlas.agents.base import SignalSide
from atlas.agents.orchestrator import WEIGHTS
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


def test_every_specialist_has_an_explicit_consensus_weight():
    names = {agent.name for agent in build_default_agents()}
    assert set(WEIGHTS) == names
    assert all(0 < weight <= 2 for weight in WEIGHTS.values())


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


def test_trend_specialist_requires_multi_ema_and_momentum_alignment():
    from atlas.agents.specialists import TrendAnalysisAgent

    bullish = TrendAnalysisAgent().analyze(
        {"ema_fast": 110, "ema_slow": 105, "ema_mid": 107, "ema_long": 100, "momentum_20_pct": 2}
    )
    conflict = TrendAnalysisAgent().analyze(
        {"ema_fast": 110, "ema_slow": 105, "ema_mid": 107, "ema_long": 115, "momentum_20_pct": 2}
    )
    assert bullish.side == SignalSide.LONG and bullish.score >= 0.7
    assert conflict.side == SignalSide.HOLD


def test_price_action_specialist_detects_rejection_wick():
    from atlas.agents.specialists import PriceActionAgent

    result = PriceActionAgent().analyze(
        {
            "price_action_signal": "bullish",
            "candle_body_ratio": 0.2,
            "lower_wick_ratio": 0.6,
            "close_location": 0.8,
        }
    )
    assert result.side == SignalSide.LONG
    assert any("rejection" in reason for reason in result.reasons)


def test_portfolio_manager_vetoes_paper_exposure_limit_without_wallet_data():
    result = build_default_agents()[-1].analyze(
        {"paper_exposure_pct": 100, "max_paper_exposure_pct": 100}
    )
    assert result.veto is True
    assert "paper exposure cap" in result.reasons[0]


def test_specialist_numeric_context_rejects_nonfinite_values():
    from atlas.agents.specialists import MarketRegimeAgent, TechnicalAnalysisAgent

    for value in (float("nan"), float("inf"), float("-inf")):
        assert TechnicalAnalysisAgent().analyze({"rsi": value}).side == SignalSide.HOLD
        assert (
            MarketRegimeAgent()
            .analyze({"ema_fast": value, "ema_slow": 100, "trend_strength": 0.8})
            .side
            == SignalSide.HOLD
        )


def test_portfolio_manager_vetoes_position_count_limit():
    result = build_default_agents()[-1].analyze(
        {"paper_open_positions": 5, "max_paper_open_positions": 5}
    )
    assert result.veto
    assert "position-count limit" in result.reasons[0]


def test_portfolio_manager_vetoes_correlation_concentration():
    result = build_default_agents()[-1].analyze(
        {
            "paper_portfolio_correlation_risk": 0.92,
            "max_paper_portfolio_correlation_risk": 0.85,
        }
    )
    assert result.veto
    assert "correlation/concentration" in result.reasons[0]


def test_global_fear_greed_is_context_only_not_a_directional_symbol_vote():
    from atlas.agents.specialists import SentimentAgent

    result = SentimentAgent().analyze({
        "sentiment_score": -0.9,
        "sentiment_scope": "global_crypto_market",
    })
    assert result.side == SignalSide.HOLD
    assert result.eligible is False
    assert "global sentiment is contextual only" in result.reasons[0]


def test_symbol_specific_sentiment_can_vote_only_with_explicit_scope():
    from atlas.agents.specialists import SentimentAgent

    result = SentimentAgent().analyze({
        "sentiment_score": -0.8,
        "sentiment_scope": "symbol_specific",
    })
    assert result.side == SignalSide.SHORT
    assert result.eligible is True
