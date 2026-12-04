"""Safe opt-in router for advisory agent AI. No provider is active by default."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass
from typing import Any

from atlas.ai.contracts import (
    AIBudgetExceeded,
    AIInvalidResponse,
    AIProvider,
    AIRequest,
    AIResponse,
    AIUnavailable,
)

_LOG = logging.getLogger(__name__)
_SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|secret|password|token)\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]+"),
)
AGENT_NAMES = frozenset(
    {
        "market_regime",
        "trend_analysis",
        "technical_analysis",
        "price_action",
        "market_structure",
        "support_resistance",
        "volume_analysis",
        "order_flow",
        "open_interest",
        "funding_rate",
        "liquidation_analysis",
        "volatility",
        "sentiment",
        "risk_management",
        "portfolio_manager",
    }
)


def redact(text: str) -> str:
    """Redact common credential patterns before logs/audit records."""
    value = text
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    return value


def sanitize_context(value: Any) -> Any:
    """Recursively remove credential-like fields and redact text values."""
    if isinstance(value, dict):
        return {
            str(key): sanitize_context(item)
            for key, item in value.items()
            if not re.search(r"(?i)(api[_-]?key|secret|password|token|credential)", str(key))
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_context(item) for item in value[:500]]
    if isinstance(value, str):
        return redact(value[:4000])
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return "[unsupported context value]"


def validate_json_object(text: str) -> dict[str, Any]:
    """Require one JSON object; reject surrounding prose and malformed content."""
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise AIInvalidResponse("AI output is not valid JSON") from exc
    if not isinstance(value, dict):
        raise AIInvalidResponse("AI output must be a JSON object")
    return value


@dataclass(frozen=True, slots=True)
class AIRouterConfig:
    enabled: bool = False
    allowed_agents: frozenset[str] = AGENT_NAMES
    max_tokens_per_request: int = 1024
    total_token_budget: int = 8192
    timeout_seconds: float = 12.0
    max_retries: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled must be a boolean")
        if not isinstance(self.allowed_agents, frozenset) or not self.allowed_agents <= AGENT_NAMES:
            raise ValueError("allowed_agents must be a frozenset of known specialists")
        for name, value in (
            ("max_tokens_per_request", self.max_tokens_per_request),
            ("total_token_budget", self.total_token_budget),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be finite and positive")
        if (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or self.max_retries < 0
        ):
            raise ValueError("max_retries must be a non-negative integer")


class AIRouter:
    """Advisory AI router with strict opt-in, budget and timeout controls."""

    def __init__(self, config: AIRouterConfig | None = None) -> None:
        self.config = config or AIRouterConfig()
        self._providers: dict[str, AIProvider] = {}
        self._routes: dict[str, str] = {}
        self._tokens_used = 0

    @property
    def tokens_used(self) -> int:
        return self._tokens_used

    def register_provider(self, provider: AIProvider) -> None:
        name = getattr(provider, "name", None)
        if not isinstance(name, str) or not name or name.strip() != name:
            raise ValueError("provider name must be a non-empty normalized string")
        if name in self._providers:
            raise ValueError(f"AI provider already registered: {name}")
        if not callable(getattr(provider, "generate", None)):
            raise ValueError("AI provider must implement generate")
        self._providers[name] = provider

    def route_agent(self, agent: str, provider_name: str) -> None:
        if agent not in AGENT_NAMES:
            raise ValueError("unknown specialist agent")
        if provider_name not in self._providers:
            raise AIUnavailable("provider is not registered")
        self._routes[agent] = provider_name

    async def ask(self, request: AIRequest) -> AIResponse:
        if not isinstance(request, AIRequest):
            raise AIInvalidResponse("request must be an AIRequest")
        if (
            not isinstance(request.system_prompt, str)
            or not isinstance(request.user_prompt, str)
            or not isinstance(request.context, dict)
        ):
            raise AIInvalidResponse("prompts must be strings and context must be an object")
        if (
            isinstance(request.temperature, bool)
            or not isinstance(request.temperature, (int, float))
            or not math.isfinite(request.temperature)
            or not 0 <= request.temperature <= 1
        ):
            raise ValueError("temperature must be finite and within [0, 1]")
        if not self.config.enabled:
            raise AIUnavailable("AI advisory integration is disabled")
        if request.agent not in AGENT_NAMES or request.agent not in self.config.allowed_agents:
            raise AIUnavailable("agent is not allow-listed")
        provider_name = self._routes.get(request.agent)
        provider = self._providers.get(provider_name or "")
        if provider is None:
            raise AIUnavailable("no provider routed for this specialist")
        if isinstance(request.max_tokens, bool) or not isinstance(request.max_tokens, int):
            raise AIBudgetExceeded("token limit must be an integer")
        if request.max_tokens < 1 or request.max_tokens > self.config.max_tokens_per_request:
            raise AIBudgetExceeded("request token limit is outside configured bounds")
        if self._tokens_used + request.max_tokens > self.config.total_token_budget:
            raise AIBudgetExceeded("configured advisory token budget exhausted")
        safe_request = AIRequest(
            agent=request.agent,
            system_prompt=redact(request.system_prompt),
            user_prompt=redact(request.user_prompt),
            context=sanitize_context(request.context),
            max_tokens=request.max_tokens,
            temperature=request.temperature,
        )
        for attempt in range(self.config.max_retries + 1):
            try:
                response = await asyncio.wait_for(
                    provider.generate(safe_request), timeout=self.config.timeout_seconds
                )
                if (
                    not isinstance(response, AIResponse)
                    or not isinstance(response.content, str)
                    or not response.content.strip()
                    or not isinstance(response.provider, str)
                    or not response.provider.strip()
                    or not isinstance(response.model, str)
                    or not response.model.strip()
                ):
                    raise AIInvalidResponse(
                        "provider returned empty or malformed response metadata"
                    )
                token_counts = (response.input_tokens, response.output_tokens)
                if any(
                    isinstance(value, bool) or not isinstance(value, int) or value < 0
                    for value in token_counts
                ):
                    raise AIInvalidResponse("provider returned invalid token counts")
                if response.output_tokens > request.max_tokens:
                    raise AIInvalidResponse("provider exceeded the requested output token limit")
                used = response.input_tokens + response.output_tokens
                if used > self.config.total_token_budget - self._tokens_used:
                    raise AIBudgetExceeded("actual provider usage exceeded configured token budget")
                self._tokens_used += used
                _LOG.info(
                    "advisory response received agent=%s provider=%s tokens=%s",
                    request.agent,
                    response.provider,
                    used,
                )
                return response
            except TimeoutError:
                if attempt >= self.config.max_retries:
                    raise AIUnavailable("provider timed out") from None
            except (AIInvalidResponse, AIBudgetExceeded):
                raise
            except Exception as exc:
                _LOG.warning(
                    "advisory provider failed agent=%s error=%s", request.agent, type(exc).__name__
                )
                if attempt >= self.config.max_retries:
                    raise AIUnavailable("provider failed") from None
        raise AIUnavailable("provider did not return a response")
