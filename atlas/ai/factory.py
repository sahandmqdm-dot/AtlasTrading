"""Environment-driven construction for the opt-in Gemini pilot."""

from __future__ import annotations

import os

from atlas.ai.gemini_provider import GeminiProvider
from atlas.ai.router import AIRouter, AIRouterConfig

PILOT_AGENT_NAMES = frozenset(
    {"trend_analysis", "support_resistance", "risk_management", "technical_analysis"}
)


def _positive_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


def _nonnegative_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _positive_float(name: str, default: float) -> float:
    value = float(os.getenv(name, str(default)))
    if not 0 < value < 300:
        raise ValueError(f"{name} must be between 0 and 300 seconds")
    return value


def build_gemini_pilot_router() -> AIRouter:
    """Build the four-route pilot router; disabled configuration makes no API calls."""
    enabled_raw = os.getenv("AI_ENABLED", "false").strip().lower()
    if enabled_raw not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("AI_ENABLED must be a boolean")
    enabled = enabled_raw in {"true", "1", "yes"}
    provider_name = os.getenv("AI_PROVIDER", "none").strip().lower()
    if enabled and provider_name != "gemini":
        raise ValueError("AI_PROVIDER must be gemini when AI_ENABLED is true")

    config = AIRouterConfig(
        enabled=enabled,
        allowed_agents=PILOT_AGENT_NAMES,
        max_tokens_per_request=_positive_int("AI_MAX_TOKENS_PER_REQUEST", 1024),
        total_token_budget=_positive_int("AI_TOTAL_TOKEN_BUDGET", 8192),
        timeout_seconds=_positive_float("AI_TIMEOUT_SECONDS", 15.0),
        max_retries=_nonnegative_int("AI_MAX_RETRIES", 1),
    )
    router = AIRouter(config)
    if not enabled:
        return router
    provider = GeminiProvider(timeout_seconds=config.timeout_seconds)
    if not provider._api_key or not provider.model:
        raise ValueError("GEMINI_API_KEY and GEMINI_MODEL must be set locally")
    router.register_provider(provider)
    for agent in PILOT_AGENT_NAMES:
        router.route_agent(agent, provider.name)
    return router
