"""Fail-closed costed OOS edge gate for paper-fleet entries."""
from __future__ import annotations
from math import isfinite
import re


def _finite_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def validate_paper_edge(decision, report: dict | None, *, minimum_evaluations: int = 30,
                         minimum_regimes: int = 3, minimum_positive_pct: float = 60.0,
                         maximum_drawdown_r: float = 10.0) -> dict:
    """Require matching immutable strategy identity and independently costed OOS edge."""
    reasons = []
    for name, value in (("minimum_evaluations", minimum_evaluations), ("minimum_regimes", minimum_regimes)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    positive_floor = _finite_number(minimum_positive_pct)
    drawdown_ceiling = _finite_number(maximum_drawdown_r)
    if positive_floor is None or not 0 <= positive_floor <= 100:
        raise ValueError("minimum_positive_pct must be finite and between 0 and 100")
    if drawdown_ceiling is None or drawdown_ceiling < 0:
        raise ValueError("maximum_drawdown_r must be finite and non-negative")

    strategy_id = getattr(decision, "strategy_id", None)
    version = getattr(decision, "strategy_version", None)
    if not isinstance(strategy_id, str) or not strategy_id.strip() or not isinstance(version, str) or not version.strip():
        reasons.append("STRATEGY_IDENTITY_MISSING")
    if not isinstance(report, dict):
        reasons.append("COSTED_OOS_EDGE_REPORT_MISSING")
    else:
        if report.get("status") != "RESEARCH_ONLY" or report.get("execution_enabled") is not False or report.get("advisory_only") is not True:
            reasons.append("EDGE_REPORT_SCOPE_INVALID")
        candidates = report.get("candidates")
        if not isinstance(candidates, list):
            reasons.append("EDGE_CANDIDATES_MISSING")
            candidates = []
        candidate = next((item for item in candidates if isinstance(item, dict)
                          and item.get("strategy_id") == strategy_id
                          and item.get("version") == version), None)
        if candidate is None:
            reasons.append("MATCHING_STRATEGY_EDGE_NOT_FOUND")
        else:
            if candidate.get("status") != "RANKED":
                reasons.append("STRATEGY_EDGE_NOT_RANKED")
            cost = candidate.get("cost_evidence")
            if not isinstance(cost, dict) or cost.get("schema_version") != 1 or cost.get("complete") is not True or cost.get("same_venue") is not True:
                reasons.append("COST_EVIDENCE_INCOMPLETE")
                cost = {}
            venue = cost.get("venue_id")
            if not isinstance(venue, str) or not venue.strip():
                reasons.append("COST_EVIDENCE_VENUE_MISSING")
            if cost.get("funding_model") != "realized_exchange_settlements":
                reasons.append("REALIZED_FUNDING_EVIDENCE_MISSING")
            if cost.get("spread_model") != "timestamped_order_book_half_spread":
                reasons.append("TIMESTAMPED_SPREAD_EVIDENCE_MISSING")
            raw_ids = cost.get("evaluation_ids")
            ids = [x for x in raw_ids if isinstance(x, str) and x.strip()] if isinstance(raw_ids, list) else []
            raw_hashes = cost.get("dataset_fingerprints")
            hashes = [x for x in raw_hashes if isinstance(x, str) and re.fullmatch(r"[a-fA-F0-9]{64}", x)] if isinstance(raw_hashes, list) else []
            if len(ids) != len(set(ids)) or len(ids) < minimum_evaluations:
                reasons.append("INSUFFICIENT_UNIQUE_COSTED_EVALUATION_IDS")
            if len(hashes) != len(set(hashes)) or len(hashes) < minimum_evaluations:
                reasons.append("INSUFFICIENT_UNIQUE_COSTED_DATASETS")
            for key in ("fee_bps_per_side_max", "slippage_bps_per_side_max"):
                number = _finite_number(cost.get(key))
                if number is None or number < 0:
                    reasons.append("COST_MODEL_PARAMETERS_INVALID")
                    break
            raw_evaluations = candidate.get("evaluation_count")
            evaluations = raw_evaluations if isinstance(raw_evaluations, int) and not isinstance(raw_evaluations, bool) else 0
            raw_regimes = candidate.get("regime_coverage")
            regimes = {item for item in raw_regimes if isinstance(item, str) and item.strip()} if isinstance(raw_regimes, list) else set()
            expectancy = _finite_number(candidate.get("expectancy_net_r_mean"))
            profit_factor = _finite_number(candidate.get("profit_factor_mean_capped"))
            positive = _finite_number(candidate.get("positive_evaluation_pct"))
            drawdown = _finite_number(candidate.get("drawdown_r_mean"))
            score = _finite_number(candidate.get("score"))
            cost_evaluations = cost.get("evaluation_count")
            if (evaluations < minimum_evaluations or len(ids) != evaluations
                    or len(hashes) != evaluations or cost_evaluations != evaluations):
                reasons.append("INSUFFICIENT_INDEPENDENT_COSTED_OOS_EVALUATIONS")
            if len(regimes) < minimum_regimes:
                reasons.append("INSUFFICIENT_REGIME_COVERAGE")
            if expectancy is None or expectancy <= 0:
                reasons.append("NET_EXPECTANCY_NOT_POSITIVE")
            if profit_factor is None or profit_factor <= 1:
                reasons.append("NET_PROFIT_FACTOR_NOT_ABOVE_ONE")
            if positive is None or positive < positive_floor:
                reasons.append("OOS_CONSISTENCY_BELOW_THRESHOLD")
            if drawdown is None or drawdown < 0 or drawdown > drawdown_ceiling:
                reasons.append("OOS_DRAWDOWN_OUTSIDE_LIMIT")
            if score is None:
                reasons.append("EDGE_SCORE_INVALID")
    return {"status": "EDGE_BLOCKED" if reasons else "EDGE_VALIDATED", "ready": not reasons,
            "strategy_id": strategy_id, "strategy_version": version, "reasons": reasons,
            "minimum_evaluations": minimum_evaluations, "minimum_regimes": minimum_regimes,
            "minimum_positive_evaluation_pct": positive_floor, "maximum_drawdown_r": drawdown_ceiling,
            "advisory_only": True, "live_execution_authorized": False}
