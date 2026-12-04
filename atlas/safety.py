"""Central safety gates. No live execution is supported."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Decision(StrEnum):
    HOLD = "HOLD"
    REJECT = "REJECT"
    PAPER_ONLY = "PAPER_ONLY"


@dataclass(frozen=True, slots=True)
class SafetyCheck:
    allowed: bool
    decision: Decision
    reasons: tuple[str, ...]


def evaluate_data_quality(
    *,
    is_valid: bool,
    is_stale: bool,
    is_supported: bool,
    source_is_mock: bool = False,
) -> SafetyCheck:
    reasons: list[str] = []
    if not is_valid:
        reasons.append("critical market data is invalid")
    if is_stale:
        reasons.append("critical market data is stale")
    if not is_supported:
        reasons.append("provider does not support this market/instrument capability")
    if source_is_mock:
        reasons.append("mock data is development-only and cannot authorize a signal")

    if reasons:
        return SafetyCheck(False, Decision.HOLD, tuple(reasons))
    return SafetyCheck(True, Decision.PAPER_ONLY, ())


def live_execution_check() -> SafetyCheck:
    """Always deny live execution in this research-only release."""
    return SafetyCheck(
        False,
        Decision.REJECT,
        ("live order execution is not implemented or permitted",),
    )
