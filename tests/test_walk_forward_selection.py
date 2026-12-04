from types import SimpleNamespace

from atlas.backtesting.walk_forward import _risk_adjusted_selection_key


def candidate(*, pnl, dd, pf, sharpe, trades):
    return SimpleNamespace(
        net_pnl=pnl,
        max_drawdown_pct=dd,
        profit_factor=pf,
        sharpe_ratio=sharpe,
        trade_count=trades,
    )


def test_risk_adjusted_objective_prefers_lower_drawdown_robust_candidate():
    high_pnl_risky = candidate(pnl=20, dd=40, pf=1.2, sharpe=0.2, trades=10)
    lower_pnl_robust = candidate(pnl=12, dd=5, pf=2.4, sharpe=1.0, trades=12)
    assert _risk_adjusted_selection_key(lower_pnl_robust, 100) > _risk_adjusted_selection_key(
        high_pnl_risky, 100
    )


def test_risk_adjusted_objective_prioritizes_minimum_training_trade_count():
    under_sampled = candidate(pnl=100, dd=1, pf=3, sharpe=3, trades=2)
    adequate_sample = candidate(pnl=5, dd=20, pf=1, sharpe=0, trades=5)
    assert _risk_adjusted_selection_key(adequate_sample, 100) > _risk_adjusted_selection_key(
        under_sampled, 100
    )
