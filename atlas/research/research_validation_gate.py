"""Fail-closed, multi-layer strategy validation for paper research only."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from typing import Mapping, Sequence

from atlas.research.evidence_gate import evaluate_strategy_evidence
from atlas.research.selection_bias import probability_of_backtest_overfitting


@dataclass(frozen=True, slots=True)
class ResearchValidationReport:
    status: str
    reasons: tuple[str, ...]
    evidence: dict[str, object]
    selection_bias: dict[str, object] | None
    dataset: dict[str, object]
    holdout: dict[str, object]
    regime: dict[str, object]
    costs: dict[str, object]
    live_execution_authorized: bool = False
    paper_execution_authorized: bool = False
    audit_id: str | None = None


def evaluate_research_validation(
    *, trade_returns_r: Sequence[float], window_returns_r: Sequence[float],
    candidate_period_returns: Mapping[str, Sequence[float]] | None,
    costs_included: bool, cost_model_id: str | None,
    dataset_integrity: Mapping[str, object] | None,
    holdout: Mapping[str, object] | None,
    regime_robustness: Mapping[str, object] | None,
    max_pbo: float = 0.20, min_trades: int = 100,
    min_expectancy_r: float = 0.0, min_profit_factor: float = 1.2,
    max_drawdown_r: float = 10.0, min_positive_windows_pct: float = 60.0,
    experiment_registry=None, experiment_fingerprint: str | None = None, holdout_spec: Mapping[str, object] | None = None,
) -> ResearchValidationReport:
    """Evaluate independent evidence layers; missing proof never passes.

    Required mappings are caller-supplied audited evidence, not inferred from
    labels. This function never places orders or grants execution permission.
    """
    audit_args_present = (experiment_registry is not None, experiment_fingerprint is not None)
    if any(audit_args_present) and not all(audit_args_present):
        raise ValueError("experiment_registry and experiment_fingerprint must be supplied together")
    if isinstance(max_pbo, bool) or not isinstance(max_pbo, (int, float)) or not isfinite(float(max_pbo)) or not 0 <= max_pbo <= 1:
        raise ValueError("max_pbo must be finite and in [0, 1]")

    evidence_report = evaluate_strategy_evidence(
        trade_returns_r=trade_returns_r, window_returns_r=window_returns_r,
        costs_included=costs_included, min_trades=min_trades,
        min_expectancy_r=min_expectancy_r, min_profit_factor=min_profit_factor,
        max_drawdown_r=max_drawdown_r,
        min_positive_windows_pct=min_positive_windows_pct,
    )
    reasons: list[str] = []
    hard_rejections: list[str] = []
    if evidence_report.status == "REJECT":
        hard_rejections.extend(evidence_report.reasons)
    elif evidence_report.status != "PAPER_RESEARCH_READY":
        reasons.extend(evidence_report.reasons)

    selection: dict[str, object] | None = None
    if candidate_period_returns is None:
        reasons.append("CSCV/PBO evidence missing")
    else:
        try:
            selection = probability_of_backtest_overfitting(candidate_period_returns)
            if float(selection["pbo_estimate"]) > max_pbo:
                hard_rejections.append(f"PBO {selection['pbo_estimate']} exceeds maximum {max_pbo}")
        except (TypeError, ValueError) as exc:
            reasons.append(f"CSCV/PBO unavailable: {exc}")

    dataset = dict(dataset_integrity or {})
    required_dataset = ("hash_verified", "chronological", "duplicates_absent", "gaps_assessed", "leakage_check_passed")
    for key in required_dataset:
        if dataset.get(key) is not True:
            reasons.append(f"Dataset integrity not verified: {key}")

    holdout_data = dict(holdout or {})
    if holdout_spec is None:
        reasons.append("Canonical holdout specification missing")
    else:
        # Validate even when no registry is configured; an attestation without
        # exact immutable OOS boundaries is not enough to pass this gate.
        from atlas.research.experiment_registry import ExperimentRegistry
        try:
            canonical_holdout_id = ExperimentRegistry.canonical_holdout_id(dict(holdout_spec))
            if dict(holdout_spec).get("dataset_hash") != dataset.get("dataset_hash"):
                reasons.append("Holdout specification dataset hash does not match dataset evidence")
            for key in ("start", "end", "timeframe", "split_version"):
                if holdout_data.get(key) != holdout_spec.get(key):
                    reasons.append(f"Holdout metadata does not match canonical specification: {key}")
            holdout_data["canonical_holdout_id"] = canonical_holdout_id
        except (TypeError, ValueError) as exc:
            reasons.append(f"Canonical holdout specification invalid: {exc}")
    if holdout_data.get("untouched") is not True:
        reasons.append("Untouched holdout not attested")
    if holdout_data.get("evaluated_once") is not True:
        reasons.append("Holdout single-use discipline not attested")
    if holdout_data.get("passed") is False:
        hard_rejections.append("Untouched holdout failed")
    elif holdout_data.get("passed") is not True:
        reasons.append("Holdout result missing")

    regime = dict(regime_robustness or {})
    if regime.get("assessed") is not True:
        reasons.append("Regime robustness assessment missing")
    if regime.get("passed") is False:
        hard_rejections.append("Regime robustness requirements failed")
    elif regime.get("passed") is not True:
        reasons.append("Regime robustness result missing")

    costs = {"included": costs_included, "model_id": cost_model_id}
    if costs_included is not True or not isinstance(cost_model_id, str) or not cost_model_id.strip():
        reasons.append("Verified transaction-cost, slippage and funding model ID required")

    if hard_rejections:
        status = "REJECTED"
        reasons = hard_rejections + reasons
    elif reasons:
        status = "INSUFFICIENT_EVIDENCE"
    elif evidence_report.status == "PAPER_RESEARCH_READY":
        status = "VALIDATED_FOR_PAPER"
    else:
        status = "RESEARCH_ONLY"

    report = ResearchValidationReport(
        status=status, reasons=tuple(reasons) or ("All validation layers passed; paper-only scope.",),
        evidence=asdict(evidence_report), selection_bias=selection,
        dataset=dataset, holdout=holdout_data, regime=regime, costs=costs,
        live_execution_authorized=False, paper_execution_authorized=False,
    )
    if experiment_registry is not None:
        audit = experiment_registry.record_validation(
            experiment_fingerprint, dict(holdout_spec), asdict(report)
        )
        report = ResearchValidationReport(**{**asdict(report), "audit_id": audit["audit_id"]})
    return report
