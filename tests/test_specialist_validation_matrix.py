from math import isfinite

from atlas.agents.base import SignalSide
from atlas.agents.specialists import build_default_agents


def test_all_fifteen_agents_reject_malformed_evidence_without_directional_vote():
    malformed = {
        "ema_fast": float("nan"),
        "ema_slow": float("inf"),
        "ema_mid": float("-inf"),
        "ema_long": True,
        "trend_strength": float("nan"),
        "momentum_20_pct": float("inf"),
        "rsi": float("nan"),
        "bollinger_position": float("inf"),
        "macd_histogram": True,
        "price_action_signal": "unknown",
        "candle_body_ratio": float("nan"),
        "upper_wick_ratio": float("inf"),
        "lower_wick_ratio": True,
        "close_location": float("-inf"),
        "breakout_up": "true",
        "breakout_down": "false",
        "support_distance_pct": float("nan"),
        "resistance_distance_pct": float("inf"),
        "volume_ratio": float("nan"),
        "order_flow_imbalance": float("inf"),
        "spread_pct": True,
        "open_interest_change_pct": float("nan"),
        "price_change_pct": float("-inf"),
        "funding_rate": float("nan"),
        "liquidation_imbalance": float("inf"),
        "liquidation_count": True,
        "atr_pct": float("nan"),
        "sentiment_score": float("inf"),
        "risk_ok": False,
        "data_quality_allowed": False,
        "paper_exposure_pct": float("nan"),
        "max_paper_exposure_pct": float("inf"),
        "paper_open_positions": True,
        "max_paper_open_positions": float("nan"),
        "paper_portfolio_correlation_risk": float("inf"),
        "max_paper_portfolio_correlation_risk": True,
    }
    agents = build_default_agents()
    assert len(agents) == 15
    assert len({agent.name for agent in agents}) == 15

    for agent in agents:
        result = agent.analyze(malformed)
        assert result.side == SignalSide.HOLD, agent.name
        assert isfinite(result.score), agent.name
        assert 0 <= result.score <= 1, agent.name
        assert not result.eligible, agent.name
        if result.veto:
            assert result.side == SignalSide.HOLD, agent.name


def test_each_specialist_has_stable_identity_and_explainable_abstention():
    results = [agent.analyze({}) for agent in build_default_agents()]
    assert len(results) == 15
    assert all(result.agent.strip() for result in results)
    assert all(result.reasons for result in results)
    assert all(result.side == SignalSide.HOLD for result in results)
    assert all(not result.eligible for result in results)
