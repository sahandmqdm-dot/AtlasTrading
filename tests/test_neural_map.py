from types import SimpleNamespace

from atlas.agents.base import AgentResult, SignalSide
from atlas.ui.neural_map import ROSTER, render_neural_map


def test_neural_map_has_fifteen_waiting_nodes_before_scan():
    html = render_neural_map(None)

    assert "AWAITING LIVE SCAN" in html
    assert html.count('class="atlas-node"') == 15
    assert "WAITING" in html


def test_neural_map_reflects_live_agent_results_and_consensus():
    results = tuple(
        AgentResult(
            agent=name,
            side=SignalSide.LONG if index < 8 else SignalSide.HOLD,
            score=0.72 if index < 8 else 0.0,
            eligible=index < 8,
            veto=index == 13,
            reasons=("test evidence",),
        )
        for index, (name, _) in enumerate(ROSTER)
    )
    scan = SimpleNamespace(
        agent_results=results,
        consensus=AgentResult(
            agent="consensus",
            side=SignalSide.LONG,
            score=0.72,
            eligible=True,
            veto=False,
            reasons=("majority",),
        ),
        data_quality=SimpleNamespace(allowed=True),
    )

    html = render_neural_map(scan)

    assert html.count('class="atlas-node"') == 15
    assert "DATA GATE PASS" in html
    assert "AGENTS EVALUATED</small><b>15/15" in html
    assert "LONG 8" in html
    assert "VETO 1" in html
    assert "test evidence" in html
