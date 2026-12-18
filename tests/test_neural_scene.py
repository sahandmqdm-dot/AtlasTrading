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
        audit=SimpleNamespace(failed_specialists=("market_regime",)),
    )
    payload = build_neural_scene_payload(scan)
    assert payload["reporting"] == 15
    assert payload["failed_count"] == 1
    assert payload["agents"][0]["execution_failed"] is True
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
    assert "Execution failures:" in html
    assert "data.failed_count" in html
    assert "CHIEF INTELLIGENCE" in html
    assert "data.chief.recommendation" in html
    assert captured["kwargs"]["height"] == 710
    assert "<!doctype html>" in html.lower()


def test_renderer_honours_reduced_motion_and_labels_canvas(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "atlas.ui.neural_scene.st.iframe", lambda html, **kwargs: captured.update(html=html)
    )
    render_3d_neural_map(None)
    html = captured["html"]
    assert "matchMedia('(prefers-reduced-motion: reduce)')" in html
    assert "if(!REDUCED_MOTION)elapsed+=dt" in html
    assert 'id="scene" role="img" aria-label=' in html
