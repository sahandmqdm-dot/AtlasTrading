from types import SimpleNamespace
from unittest.mock import Mock

from atlas.ui import validation_panel


def _report(status="RESEARCH"):
    return SimpleNamespace(
        status=status,
        reasons=("Insufficient sample",),
        validation_score=15.0,
        walk_forward=SimpleNamespace(
            trade_count=12, profit_factor=0.3, net_pnl=-2.0, max_drawdown_pct=8.0
        ),
        total_windows=4,
        positive_windows=1,
        monte_carlo_median_return_pct=-3.0,
        monte_carlo_loss_probability_pct=90.0,
        monte_carlo_dd95_pct=30.0,
        funding_coverage_pct=100.0,
        funding_observations=3,
        parameter_stability=((1.8, 2.0, 0.3),),
    )


def test_render_validation_report_shows_research_warning_and_metrics(monkeypatch):
    fake_column = SimpleNamespace(metric=Mock())
    monkeypatch.setattr(validation_panel.st, "columns", lambda n: [fake_column] * n)
    for name in ("success", "warning", "error", "write", "caption", "dataframe"):
        monkeypatch.setattr(validation_panel.st, name, Mock())
    validation_panel.render_validation_report(_report())
    validation_panel.st.warning.assert_called_once()
    validation_panel.st.dataframe.assert_called_once()
    validation_panel.st.caption.assert_called_once()
    assert "15-agent consensus" in validation_panel.st.caption.call_args.args[0]
    assert fake_column.metric.call_count == 7


def test_render_validation_report_uses_success_for_paper_approval(monkeypatch):
    fake_column = SimpleNamespace(metric=Mock())
    monkeypatch.setattr(validation_panel.st, "columns", lambda n: [fake_column] * n)
    for name in ("success", "warning", "error", "write", "caption", "dataframe"):
        monkeypatch.setattr(validation_panel.st, name, Mock())
    report = _report("PAPER_APPROVED")
    validation_panel.render_validation_report(report)
    validation_panel.st.success.assert_called_once()
    validation_panel.st.warning.assert_not_called()
