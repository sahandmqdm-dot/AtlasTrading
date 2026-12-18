"""AI response parsing and evidence-only advisory constraints."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from atlas.ai.contracts import AIInvalidResponse
from atlas.ai.router import validate_json_object


@dataclass(frozen=True, slots=True)
class AgentAdvice:
    summary: str
    side: str
    confidence: float
    evidence: tuple[str, ...]
    limitations: tuple[str, ...]


def parse_agent_advice(content: str) -> AgentAdvice:
    payload: dict[str, Any] = validate_json_object(content)
    side = payload.get("side")
    confidence = payload.get("confidence")
    summary = payload.get("summary")
    evidence = payload.get("evidence", [])
    limitations = payload.get("limitations", [])
    if side not in {"LONG", "SHORT", "HOLD"}:
        raise AIInvalidResponse("side must be LONG, SHORT or HOLD")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise AIInvalidResponse("confidence must be numeric")
    if not 0 <= confidence <= 1:
        raise AIInvalidResponse("confidence outside [0, 1]")
    if not isinstance(summary, str) or len(summary) > 1000:
        raise AIInvalidResponse("summary must be a bounded string")
    for key, values in (("evidence", evidence), ("limitations", limitations)):
        if (
            not isinstance(values, list)
            or len(values) > 12
            or any(not isinstance(item, str) or len(item) > 300 for item in values)
        ):
            raise AIInvalidResponse(f"{key} must be a bounded string list")
    if side == "HOLD" and confidence != 0:
        raise AIInvalidResponse("HOLD advice must have zero directional confidence")
    return AgentAdvice(summary, side, float(confidence), tuple(evidence), tuple(limitations))
