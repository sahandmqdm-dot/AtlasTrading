"""Common contracts for research agents."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol


class SignalSide(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"
    HOLD = "HOLD"


@dataclass(frozen=True, slots=True)
class AgentResult:
    agent: str
    side: SignalSide
    score: float
    eligible: bool
    veto: bool
    reasons: tuple[str, ...] = ()


class Agent(Protocol):
    name: str

    def analyze(self, market_context: dict[str, Any]) -> AgentResult: ...
