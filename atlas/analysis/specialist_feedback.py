"""Shared, deterministic mapping from specialist evidence to Chief feedback."""

from __future__ import annotations

from typing import Any

SPECIALIST_EVIDENCE_FAMILIES = {
    "market_regime": "trend", "trend_analysis": "trend", "volatility": "trend",
    "technical_analysis": "momentum",
    "price_action": "structure", "market_structure": "structure", "support_resistance": "structure",
    "volume_analysis": "flow", "order_flow": "flow",
    "open_interest": "derivatives", "funding_rate": "derivatives", "liquidation_analysis": "derivatives",
    "sentiment": "sentiment", "risk_management": "risk", "portfolio_manager": "risk",
}


def specialist_evidence_family(agent: str) -> str:
    """Return the declared evidence family for a specialist role."""
    return SPECIALIST_EVIDENCE_FAMILIES.get(agent, "unclassified")


def classify_chief_feedback(item: Any | None, final: Any | None, chief: Any | None) -> str:
    """Classify one report without confusing alignment with final acceptance."""
    if item is None:
        return "MISSING"
    if bool(getattr(item, "veto", True)):
        return "VETO"
    if not bool(getattr(item, "eligible", False)):
        return "INELIGIBLE"
    side = getattr(getattr(item, "side", None), "value", None)
    final_side = getattr(final, "side", None)
    if getattr(final, "status", None) != "DECIDED" or final_side not in {"LONG", "SHORT"}:
        return "CONTRIBUTING_NO_FINAL_DIRECTION"
    if side != final_side:
        return "CONFLICTS_WITH_ADJUDICATOR"
    if (
        getattr(chief, "status", None) == "PAPER_CANDIDATE"
        and getattr(chief, "recommendation", None) in {"BUY", "SELL"}
    ):
        return "ACCEPTED_BY_CHIEF"
    return "ALIGNED_BUT_CHIEF_BLOCKED"


def summarize_chief_feedback(items: list[dict[str, Any]]) -> dict[str, int]:
    """Count every expected feedback state; missing reports remain visible."""
    states = (
        "ACCEPTED_BY_CHIEF", "ALIGNED_BUT_CHIEF_BLOCKED",
        "CONFLICTS_WITH_ADJUDICATOR", "CONTRIBUTING_NO_FINAL_DIRECTION",
        "INELIGIBLE", "VETO", "MISSING",
    )
    return {state: sum(item.get("chief_feedback") == state for item in items) for state in states}
