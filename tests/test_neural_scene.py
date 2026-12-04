from types import SimpleNamespace

from atlas.agents.base import AgentResult, SignalSide
from atlas.ui.neural_map import ROSTER
from atlas.ui.neural_scene import build_neural_scene_payload, render_3d_neural_map


def test_scene_payload_has_fifteen_idle_agents_without_scan():
    payload = build_neural_scene_payload(None)
    assert len(payload["agents"]) == 15
    assert payload["reporting"] == 0
    assert all(agent["state"] == "WAIT" and not agent["active"] for agent in payload["agents"])
    assert payload["gate"] == "WAITING"


def test_scene_payload_uses_only_actual_specialist_reports():
    results = tuple(
        AgentResult(
            agent=name,
            side=SignalSide.LONG if index < 8 else SignalSide.HOLD,
            score=0.72 if index < 8 else 0.0,
            eligible=index < 8,
            veto=index == 13,
            reasons=("actual test evidence",),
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
        final_decision=SimpleNamespace(
            side="LONG",
            status="DECIDED",
            confidence=0.76,
            reasoning=("Two families confirmed",),
        ),
    )
    payload = build_neural_scene_payload(scan)
    assert payload["reporting"] == 15
    assert payload["counts"]["LONG"] == 8
    assert payload["counts"]["VETO"] == 1
    assert all(agent["active"] for agent in payload["agents"])
    assert payload["agents"][0]["reasons"] == ["actual test evidence"]
    assert payload["decision"] == {
        "side": "LONG",
        "status": "DECIDED",
        "confidence": 0.76,
        "reasoning": ["Two families confirmed"],
    }


def test_scene_payload_displays_aci_recommendation_separately_from_weighted_consensus():
    chief = SimpleNamespace(
        recommendation="NO_TRADE",
        status="BLOCKED",
        evidence_strength_score=0.0,
        direction=None,
        blockers=("Mark price stale",),
    )
    payload = build_neural_scene_payload(None, chief_decision=chief)
    assert payload["chief"] == {
        "recommendation": "NO_TRADE",
        "status": "BLOCKED",
        "evidence_strength": 0.0,
        "direction": "",
        "blockers": ["Mark price stale"],
    }


def test_scene_error_does_not_fabricate_activity():
    payload = build_neural_scene_payload(None, "feed unavailable")
    assert payload["core_state"] == "FEED UNAVAILABLE"
    assert payload["reporting"] == 0
    assert not any(agent["active"] for agent in payload["agents"])


def test_renderer_embeds_local_bundle_and_has_2d_fallback(monkeypatch):
    captured = {}

    def fake_iframe(html, **kwargs):
        captured["html"] = html
        captured["kwargs"] = kwargs

    monkeypatch.setattr("atlas.ui.neural_scene.st.iframe", fake_iframe)
    render_3d_neural_map(None)
    html = captured["html"]
    assert "cdn.jsdelivr.net/npm/three" not in html
    assert "window.AtlasThree" in html
    # The iframe runtime is self-contained classic JavaScript; module loading
    # is intentionally avoided in Streamlit's sandboxed srcdoc iframe.
    assert '<script type="module">' not in html
    assert html.count("<script>") == 2
    assert "3D UNAVAILABLE - 2D FALLBACK" in html
    assert "3D UNAVAILABLE" in html
    assert "No synthetic agent activity is being displayed" in html
    assert "REPORTING SPECIALISTS" in html
    assert "CHIEF INTELLIGENCE" in html
    assert "data.chief.recommendation" in html
    assert "data.bridge_status" in html
    assert "a.consensus_role" in html
    assert "a.weighted_influence" in html
    assert "a.adjudicator_role" in html
    assert captured["kwargs"]["height"] == 710
    assert "<!doctype html>" in html.lower()


def test_scene_payload_exposes_per_agent_chief_feedback():
    names = [name for name, _ in ROSTER]
    results = tuple(
        AgentResult(
            agent=name,
            side=(SignalSide.SHORT if index == 1 else SignalSide.LONG),
            score=0.8,
            eligible=True,
            veto=(index == 2),
            reasons=("independent evidence",),
        )
        for index, name in enumerate(names)
    )
    scan = SimpleNamespace(
        agent_results=results,
        consensus=AgentResult("consensus", SignalSide.LONG, 0.8, True, False, ()),
        data_quality=SimpleNamespace(allowed=True),
        final_decision=SimpleNamespace(side="LONG", status="DECIDED", confidence=0.8, reasoning=()),
    )
    chief = SimpleNamespace(
        recommendation="BUY", status="PAPER_CANDIDATE", evidence_strength_score=0.8,
        direction="LONG", blockers=(),
    )
    payload = build_neural_scene_payload(scan, chief_decision=chief)
    by_id = {agent["id"]: agent for agent in payload["agents"]}
    assert by_id["market_regime"]["evidence_family"] == "trend"
    assert by_id["market_regime"]["chief_feedback"] == "ACCEPTED_BY_CHIEF"
    assert by_id["trend_analysis"]["chief_feedback"] == "CONFLICTS_WITH_ADJUDICATOR"
    assert by_id["technical_analysis"]["chief_feedback"] == "VETO"
    assert payload["chief_feedback_counts"]["ACCEPTED_BY_CHIEF"] == 13
    assert payload["chief_feedback_counts"]["CONFLICTS_WITH_ADJUDICATOR"] == 1
    assert payload["chief_feedback_counts"]["VETO"] == 1
    assert sum(payload["chief_feedback_counts"].values()) == 15


def test_scene_payload_marks_aligned_agents_when_chief_is_blocked():
    results = tuple(
        AgentResult(name, SignalSide.LONG, 0.7, True, False, ("trend evidence",))
        for name, _ in ROSTER
    )
    scan = SimpleNamespace(
        agent_results=results,
        consensus=AgentResult("consensus", SignalSide.LONG, 0.7, True, False, ()),
        data_quality=SimpleNamespace(allowed=True),
        final_decision=SimpleNamespace(side="LONG", status="DECIDED", confidence=0.7, reasoning=()),
    )
    chief = SimpleNamespace(recommendation="NO_TRADE", status="BLOCKED", evidence_strength_score=0.0, direction=None, blockers=("Mark stale",))
    payload = build_neural_scene_payload(scan, chief_decision=chief)
    assert all(agent["chief_feedback"] == "ALIGNED_BUT_CHIEF_BLOCKED" for agent in payload["agents"])
    assert payload["chief_feedback_counts"]["ALIGNED_BUT_CHIEF_BLOCKED"] == 15
