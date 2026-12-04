"""Tests for the opt-in provider-agnostic AI advisory layer."""

import asyncio

import pytest

from atlas.ai.advice import parse_agent_advice
from atlas.ai.contracts import (
    AIBudgetExceeded,
    AIInvalidResponse,
    AIRequest,
    AIResponse,
    AIUnavailable,
)
from atlas.ai.router import AIRouter, AIRouterConfig, redact


class FakeProvider:
    name = "fake"

    async def generate(self, request):
        return AIResponse(
            "fake",
            "fake-model",
            '{"side":"LONG","confidence":0.6,"summary":"test","evidence":["x"],"limitations":[]}',
            5,
            3,
        )


class SlowProvider:
    name = "slow"

    async def generate(self, request):
        await asyncio.sleep(0.2)
        return AIResponse("slow", "slow-model", "ok")


def req(max_tokens=100):
    return AIRequest("technical_analysis", "test system", "test prompt", max_tokens=max_tokens)


def test_router_disabled_by_default():
    async def run():
        router = AIRouter()
        router.register_provider(FakeProvider())
        router.route_agent("technical_analysis", "fake")
        with pytest.raises(AIUnavailable):
            await router.ask(req())

    asyncio.run(run())


def test_router_routes_allowlisted_agent_and_tracks_usage():
    async def run():
        router = AIRouter(AIRouterConfig(enabled=True, max_tokens_per_request=200))
        router.register_provider(FakeProvider())
        router.route_agent("technical_analysis", "fake")
        response = await router.ask(req())
        assert response.provider == "fake"
        assert router.tokens_used == 8

    asyncio.run(run())


def test_router_blocks_unknown_agent_and_budget_excess():
    async def run():
        router = AIRouter(AIRouterConfig(enabled=True, max_tokens_per_request=10))
        router.register_provider(FakeProvider())
        router.route_agent("technical_analysis", "fake")
        with pytest.raises(AIBudgetExceeded):
            await router.ask(req(max_tokens=11))
        with pytest.raises(ValueError):
            router.route_agent("not_an_agent", "fake")

    asyncio.run(run())


def test_router_timeout_fails_closed():
    async def run():
        router = AIRouter(AIRouterConfig(enabled=True, timeout_seconds=0.01, max_retries=0))
        router.register_provider(SlowProvider())
        router.route_agent("technical_analysis", "slow")
        with pytest.raises(AIUnavailable):
            await router.ask(req())

    asyncio.run(run())


def test_advice_parser_validates_structure_and_confidence():
    parsed = parse_agent_advice(
        '{"side":"SHORT","confidence":0.72,"summary":"test","evidence":["trend"],"limitations":[]}'
    )
    assert parsed.side == "SHORT" and parsed.confidence == 0.72
    with pytest.raises(AIInvalidResponse):
        parse_agent_advice(
            '{"side":"BUY","confidence":1.2,"summary":"x","evidence":[],"limitations":[]}'
        )


def test_redaction_masks_secret_patterns():
    assert "topsecret" not in redact("api_key=topsecret")
    assert "[REDACTED]" in redact("Bearer abcdefgh")


def test_router_scrubs_sensitive_context_fields():
    class CaptureProvider:
        name = "capture"
        captured = None

        async def generate(self, request):
            self.captured = request.context
            return AIResponse("capture", "model", "advisory", 2, 2)

    async def run():
        provider = CaptureProvider()
        router = AIRouter(AIRouterConfig(enabled=True))
        router.register_provider(provider)
        router.route_agent("technical_analysis", "capture")
        await router.ask(
            AIRequest(
                "technical_analysis",
                "sys",
                "prompt",
                context={
                    "price": 10,
                    "api_key": "secret",
                    "nested": {"password": "pw", "trend": "up"},
                },
            )
        )
        assert provider.captured == {"price": 10, "nested": {"trend": "up"}}

    asyncio.run(run())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_tokens_per_request": 0},
        {"max_tokens_per_request": True},
        {"total_token_budget": -1},
        {"total_token_budget": 1.5},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("inf")},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": True},
        {"max_retries": -1},
        {"max_retries": True},
        {"allowed_agents": frozenset({"not_a_specialist"})},
        {"allowed_agents": {"technical_analysis"}},
        {"enabled": 1},
    ],
)
def test_ai_router_config_rejects_unsafe_or_malformed_limits(kwargs):
    with pytest.raises(ValueError):
        AIRouterConfig(**kwargs)


def test_ai_router_rejects_duplicate_or_invalid_providers():
    router = AIRouter()
    provider = FakeProvider()
    router.register_provider(provider)
    with pytest.raises(ValueError, match="already registered"):
        router.register_provider(provider)

    class InvalidProvider:
        name = "invalid"

    with pytest.raises(ValueError, match="implement generate"):
        router.register_provider(InvalidProvider())


def test_router_rejects_malformed_prompt_types():
    async def run():
        router = AIRouter(AIRouterConfig(enabled=True))
        router.register_provider(FakeProvider())
        router.route_agent("technical_analysis", "fake")
        with pytest.raises(AIInvalidResponse, match="prompts must be strings"):
            await router.ask(AIRequest("technical_analysis", 3, "prompt"))
        with pytest.raises(ValueError, match="temperature"):
            await router.ask(AIRequest("technical_analysis", "sys", "prompt", temperature="bad"))

    asyncio.run(run())


def test_router_rejects_non_integer_provider_token_usage():
    class BadUsageProvider:
        name = "bad-usage"

        async def generate(self, request):
            return AIResponse("bad-usage", "model", "answer", 2.5, 1)

    async def run():
        router = AIRouter(AIRouterConfig(enabled=True))
        router.register_provider(BadUsageProvider())
        router.route_agent("technical_analysis", "bad-usage")
        with pytest.raises(AIInvalidResponse, match="token counts"):
            await router.ask(req())

    asyncio.run(run())


def test_router_rejects_actual_usage_that_exceeds_total_budget():
    class OverBudgetProvider:
        name = "over-budget"

        async def generate(self, request):
            return AIResponse("over-budget", "model", "answer", 2, 4)

    async def run():
        router = AIRouter(
            AIRouterConfig(enabled=True, max_tokens_per_request=5, total_token_budget=5)
        )
        router.register_provider(OverBudgetProvider())
        router.route_agent("technical_analysis", "over-budget")
        with pytest.raises(AIBudgetExceeded, match="actual provider usage"):
            await router.ask(req(max_tokens=5))
        assert router.tokens_used == 0

    asyncio.run(run())
