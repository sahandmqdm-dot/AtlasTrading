"""Tests for the Gemini adapter and isolated three-agent pilot."""
import asyncio
import json

import pytest

from atlas.ai.contracts import AIRequest, AIResponse, AIUnavailable
from atlas.ai.advice import parse_agent_advice
from atlas.ai.factory import build_gemini_pilot_router
from atlas.ai.gemini_provider import GeminiProvider
from atlas.ai.pilot import PILOT_PROFILES, _validate_evidence, run_gemini_pilot
from atlas.ai.router import AIRouter, AIRouterConfig


def test_gemini_provider_requires_credentials_and_model(monkeypatch):
    # Make the missing-credentials case deterministic regardless of local .env.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    provider = GeminiProvider(api_key="", model="")
    with pytest.raises(AIUnavailable):
        asyncio.run(provider.generate(AIRequest("trend_analysis", "sys", "prompt")))


def test_gemini_provider_builds_expected_request(monkeypatch):
    provider = GeminiProvider(api_key="x" * 32, model="gemini-test")
    captured = {}

    def fake_post(url, body):
        captured["url"] = url
        captured["payload"] = json.loads(body)
        return {
            "candidates": [{"content": {"parts": [{"text": '{"side":"HOLD","confidence":0,"summary":"n/a","evidence":[],"limitations":["no data"]}'}]}}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 8},
        }

    monkeypatch.setattr(provider, "_post", fake_post)
    result = asyncio.run(provider.generate(AIRequest("trend_analysis", "sys", "prompt", {"x": 1})))
    assert result.provider == "gemini"
    assert result.input_tokens == 12 and result.output_tokens == 8
    assert captured["payload"]["generationConfig"]["responseMimeType"] == "application/json"
    assert captured["payload"]["contents"][0]["parts"][0]["text"].endswith('{"x":1}')
    prompt_text = captured["payload"]["contents"][0]["parts"][0]["text"]
    assert "\n\nDATA_CONTEXT_JSON:\n" in prompt_text


def test_factory_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("AI_ENABLED", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    router = build_gemini_pilot_router()
    assert router.config.enabled is False


def test_factory_requires_key_and_model_when_enabled(monkeypatch):
    monkeypatch.setenv("AI_ENABLED", "true")
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GEMINI_MODEL", "")
    with pytest.raises(ValueError, match="must be set locally"):
        build_gemini_pilot_router()


class FakeGemini:
    name = "gemini"

    async def generate(self, request):
        content = {
            "side": "HOLD", "confidence": 0,
            "summary": f"Insufficient for {request.agent}",
            "evidence": ["symbol: provided"], "limitations": ["insufficient data"],
        }
        return AIResponse("gemini", "fake-model", json.dumps(content), 10, 10)


def _router(provider):
    router = AIRouter(AIRouterConfig(enabled=True, max_tokens_per_request=600, total_token_budget=5000))
    router.register_provider(provider)
    for name in (*PILOT_PROFILES, "technical_analysis"):
        router.route_agent(name, provider.name)
    return router


def test_evidence_validator_accepts_real_nested_context_paths():
    advice = parse_agent_advice(json.dumps({
        "side": "HOLD", "confidence": 0, "summary": "test",
        "evidence": ["market_context.trend_regime", "market_context.levels[0].price"],
        "limitations": [],
    }))
    _validate_evidence(
        advice,
        {"market_context": {"trend_regime": "neutral", "levels": [{"price": 100.0}]}},
        "trend_analysis",
    )


def test_evidence_validator_rejects_unknown_nested_context_paths():
    advice = parse_agent_advice(json.dumps({
        "side": "HOLD", "confidence": 0, "summary": "test",
        "evidence": ["market_context.fabricated_field"], "limitations": [],
    }))
    with pytest.raises(ValueError, match="supplied context paths"):
        _validate_evidence(advice, {"market_context": {"trend_regime": "neutral"}}, "trend_analysis")


def test_pilot_runs_three_specialists_and_commander_without_execution_authority():
    async def run():
        result = await run_gemini_pilot(
            _router(FakeGemini()), symbol="BTCUSDT", timeframe="15m",
            market_context={"symbol": "BTCUSDT", "trend": "neutral"},
            deterministic_baseline={"side": "HOLD"},
        )
        assert result.status == "complete"
        assert len(result.reports) == 3
        assert result.commander is not None
        assert result.advisory_only is True
        assert result.execution_authorized is False
        assert len(result.data_fingerprint) == 64
    asyncio.run(run())


def test_pilot_fails_closed_on_unverified_specialist_evidence():
    class BadEvidence:
        name = "bad"
        async def generate(self, request):
            return AIResponse(
                "bad", "model",
                '{"side":"LONG","confidence":0.7,"summary":"x","evidence":["fabricated: true"],"limitations":[]}',
                1, 1,
            )

    async def run():
        result = await run_gemini_pilot(
            _router(BadEvidence()), symbol="BTCUSDT", timeframe="15m",
            market_context={"trend": "up"},
        )
        assert result.status == "incomplete"
        assert not result.reports
        assert result.commander is None
    asyncio.run(run())


def test_pilot_fails_closed_on_unverified_commander_evidence():
    class BadCommander:
        name = "bad-commander"
        async def generate(self, request):
            evidence = ["symbol: BTCUSDT"] if request.agent != "technical_analysis" else ["invented: fact"]
            content = {
                "side": "HOLD", "confidence": 0, "summary": "review",
                "evidence": evidence, "limitations": [],
            }
            return AIResponse("bad-commander", "model", json.dumps(content), 1, 1)

    async def run():
        result = await run_gemini_pilot(
            _router(BadCommander()), symbol="BTCUSDT", timeframe="15m",
            market_context={"trend": "up"},
        )
        assert result.status == "incomplete"
        assert len(result.reports) == 3
        assert result.commander is None
        assert any(error.startswith("commander:ValueError") for error in result.errors)
    asyncio.run(run())


def test_pilot_optional_journal_capture_persists_specialists_and_commander(tmp_path):
    from atlas.ai.prediction_journal import PredictionJournal
    async def run():
        journal = PredictionJournal(tmp_path / "pilot-journal.db")
        result = await run_gemini_pilot(
            _router(FakeGemini()), symbol="BTCUSDT", timeframe="15m",
            market_context={"symbol": "BTCUSDT", "trend": "neutral", "mark_price": 100},
            journal=journal, entry_close=100.0,
        )
        assert result.status == "complete"
        assert len(result.journaled_ids) == 12
        pending = journal.pending(limit=20)
        assert len(pending) == 12
        assert {x["agent"] for x in pending} == {*PILOT_PROFILES, "technical_analysis"}
        assert {x["horizon_bars"] for x in pending} == {1, 4, 12}
    asyncio.run(run())


def test_pilot_journal_capture_requires_explicit_price(tmp_path):
    from atlas.ai.prediction_journal import PredictionJournal
    async def run():
        with pytest.raises(ValueError, match="entry_close is required"):
            await run_gemini_pilot(
                _router(FakeGemini()), symbol="BTCUSDT", timeframe="15m",
                market_context={"symbol": "BTCUSDT", "trend": "neutral"},
                journal=PredictionJournal(tmp_path / "pilot-journal.db"),
            )
    asyncio.run(run())


def test_historical_adaptive_context_scopes_diagnostics_by_horizon_and_regime():
    from atlas.ai.pilot import _historical_adaptive_context

    class JournalStub:
        def __init__(self):
            self.calls = []

        def adaptive_evidence(self, **kwargs):
            self.calls.append(kwargs)
            return {"status": "INSUFFICIENT_SAMPLE", "sample_size": 0,
                    "minimum_samples": kwargs["minimum_samples"], "weights": [],
                    "independence": "NOT_MEASURED"}

    journal = JournalStub()
    context = _historical_adaptive_context(
        journal, symbol="ETHUSDT", timeframe="5m", regime="TREND",
    )
    assert [call["horizon_bars"] for call in journal.calls] == [1, 4, 12]
    assert all(call["symbol"] == "ETHUSDT" and call["timeframe"] == "5m" for call in journal.calls)
    assert context["scope"]["regime"] == "TREND"
    assert all(row["status"] == "INSUFFICIENT_SAMPLE" for row in context["diagnostics_by_horizon"].values())
    assert context["advisory_only"] is True
    assert context["execution_authorized"] is False


def test_commander_context_contains_adjudicator_output():
    class CaptureCommander:
        name = "capture"
        def __init__(self):
            self.requests = []
        async def generate(self, request):
            self.requests.append(request)
            content = {"side":"HOLD","confidence":0,"summary":"review",
                      "evidence":["symbol: provided"],"limitations":[]}
            return AIResponse("capture","test",json.dumps(content),1,1)

    async def run():
        provider = CaptureCommander()
        result = await run_gemini_pilot(
            _router(provider), symbol="ETHUSDT", timeframe="5m",
            market_context={"symbol":"ETHUSDT","trend":"neutral","data_valid":True},
        )
        assert result.status == "complete"
        commander_req = provider.requests[-1]
        conflict = commander_req.context["conflict_adjudication"]
        assert conflict["status"] in {"BLOCKED", "CAUTION", "REVIEW"}
        assert conflict["advisory_only"] is True
        assert conflict["execution_authorized"] is False
        assert "evidence_families" in conflict and "reasons" in conflict
    asyncio.run(run())
