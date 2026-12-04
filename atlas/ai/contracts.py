"""Typed contracts for optional specialist AI providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class AIRequest:
    agent: str
    system_prompt: str
    user_prompt: str
    context: dict[str, Any] = field(default_factory=dict)
    max_tokens: int = 512
    temperature: float = 0.0


@dataclass(frozen=True, slots=True)
class AIResponse:
    provider: str
    model: str
    content: str
    input_tokens: int = 0
    output_tokens: int = 0


class AIProvider(Protocol):
    name: str

    async def generate(self, request: AIRequest) -> AIResponse:
        """Generate advisory text; never execute trading actions."""
        ...


class AIError(RuntimeError):
    """Base error for advisory AI layer."""


class AIUnavailable(AIError):
    """Provider is missing or disabled."""


class AIInvalidResponse(AIError):
    """Provider output failed validation."""


class AIBudgetExceeded(AIError):
    """Request exceeds configured token budget."""
