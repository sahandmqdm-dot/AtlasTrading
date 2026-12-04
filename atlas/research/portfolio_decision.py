"""Fail-closed research portfolio decision pipeline; never authorizes execution."""
from __future__ import annotations

from math import isfinite

from atlas.research.correlation_portfolio import (
    allocate_correlation_penalized_research_weights,
)
from atlas.research.risk_orchestrator import orchestrate_research_risk


def build_research_portfolio_decision(
    *,
    fleet_report: dict,
    capital_protection_report: dict,
    correlation_report: dict | None,
    stress_report: dict | None,
    risk_budget_pct: float = 1.0,
    max_strategy_weight_pct: float = 35.0,
    min_score: float = 0.0,
    max_stress_loss_pct: float = 10.0,
    high_correlation_threshold: float = 0.8,
) -> dict:
    """Combine existing evidence reports and allocate only on an explicit clear verdict.

    This is a research-only orchestration layer. It does not create signals, size
    exchange orders, inspect margin, or connect to a live execution path.
    Missing/weak diagnostics result in zero allocation (fail closed).
    """
    for value, name in (
        (risk_budget_pct, "risk_budget_pct"),
        (max_strategy_weight_pct, "max_strategy_weight_pct"),
        (min_score, "min_score"),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f"{name} must be finite numeric")
    if not 0 < risk_budget_pct <= 100:
        raise ValueError("risk_budget_pct must be in (0, 100]")
    if not 0 < max_strategy_weight_pct <= 100:
        raise ValueError("max_strategy_weight_pct must be in (0, 100]")

    verdict = orchestrate_research_risk(
        fleet_report=fleet_report,
        capital_protection_report=capital_protection_report,
        correlation_report=correlation_report,
        stress_report=stress_report,
        max_stress_loss_pct=max_stress_loss_pct,
        high_correlation_threshold=high_correlation_threshold,
    )

    allocation = {
        "status": "BLOCKED",
        "allocations": [],
        "allocated_pct": 0.0,
        "unallocated_pct": float(risk_budget_pct),
        "reason": "Research risk verdict is not RESEARCH_CLEAR.",
        "execution_enabled": False,
        "advisory_only": True,
    }
    if verdict["status"] == "RESEARCH_CLEAR":
        allocation = allocate_correlation_penalized_research_weights(
            fleet_report,
            correlation_report,
            risk_budget_pct=float(risk_budget_pct),
            max_weight_pct=float(max_strategy_weight_pct),
            min_score=float(min_score),
        )

    return {
        "status": "RESEARCH_ONLY",
        "risk_verdict": verdict,
        "allocation": allocation,
        "allocation_permitted": verdict["status"] == "RESEARCH_CLEAR",
        "risk_budget_pct": float(risk_budget_pct),
        "max_strategy_weight_pct": float(max_strategy_weight_pct),
        "limitations": [
            "Research weights are not position sizes or trading instructions.",
            "The verdict depends on caller-supplied reports and their data provenance.",
            "Correlation neighbor penalty is heuristic, not covariance optimization.",
            "Margin, liquidation, market impact, and live execution are not modeled.",
        ],
        "advisory_only": True,
        "execution_enabled": False,
        "live_trading_authorized": False,
    }
