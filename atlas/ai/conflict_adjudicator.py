"""Explainable evidence-conflict diagnostics. Research-only; never authorizes execution."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Iterable


@dataclass(frozen=True, slots=True)
class ConflictReport:
    status: str
    recommendation: str
    conflict_level: str
    directional_conflict: bool
    regime_conflict: bool
    risk_veto: bool
    invalid_evidence_agents: tuple[str, ...]
    long_agents: tuple[str, ...]
    short_agents: tuple[str, ...]
    hold_agents: tuple[str, ...]
    evidence_families: tuple[str, ...]
    reasons: tuple[str, ...]
    advisory_only: bool = True
    execution_authorized: bool = False


_VALID_SIDES = {"LONG", "SHORT", "HOLD"}
_VALID_REGIMES = {"TREND", "RANGE", "HIGH_VOLATILITY", "UNKNOWN"}


def _family(path: str) -> str:
    token = path.lower()
    if any(x in token for x in ("trend", "ema", "adx", "momentum")):
        return "trend"
    if any(x in token for x in ("support", "resistance", "swing", "structure")):
        return "structure"
    if any(x in token for x in ("rsi", "macd", "oscillator")):
        return "oscillator"
    if any(x in token for x in ("volume", "order_flow", "liquidity")):
        return "volume_flow"
    if any(x in token for x in ("funding", "open_interest", "liquidation")):
        return "derivatives"
    if any(x in token for x in ("volatility", "atr")):
        return "volatility"
    if any(x in token for x in ("risk", "margin", "leverage")):
        return "risk"
    return "unclassified"


def adjudicate_conflicts(
    reports: Iterable[dict],
    *,
    regime_reports: Iterable[str] = (),
    risk_veto: bool = False,
    data_valid: bool = True,
    minimum_directional: int = 2,
) -> ConflictReport:
    """Summarize disagreements without confidence-weighted voting or false independence."""
    if isinstance(minimum_directional, bool) or not isinstance(minimum_directional, int) or minimum_directional < 1:
        raise ValueError("minimum_directional must be a positive integer")
    if not isinstance(risk_veto, bool) or not isinstance(data_valid, bool):
        raise ValueError("risk_veto and data_valid must be booleans")

    items = list(reports)
    names = [item.get("agent") for item in items if isinstance(item, dict)]
    if len(names) != len(items) or any(not isinstance(n, str) or not n.strip() for n in names) or len(set(names)) != len(names):
        return ConflictReport("INVALID_INPUT", "HOLD", "HIGH", False, False, risk_veto,
                             ("INPUT",), (), (), (), (), ("Invalid or duplicate agent report.",))

    invalid = []
    directional = {"LONG": [], "SHORT": []}
    holds = []
    families = set()
    for report in items:
        agent = report["agent"]
        side = report.get("side")
        confidence = report.get("confidence")
        evidence = report.get("evidence", [])
        if (side not in _VALID_SIDES or isinstance(confidence, bool)
                or not isinstance(confidence, (int, float)) or not isfinite(confidence)
                or not 0 <= confidence <= 1 or not isinstance(evidence, (list, tuple))
                or any(not isinstance(e, str) for e in evidence)
                or (side == "HOLD" and confidence != 0)):
            invalid.append(agent)
            continue
        if side == "HOLD":
            holds.append(agent)
        else:
            directional[side].append(agent)
            families.update(_family(path.split(":", 1)[0].strip()) for path in evidence)

    regimes = {str(value).strip().upper() for value in regime_reports}
    regimes.discard("UNKNOWN")
    regime_conflict = len(regimes) > 1
    directional_conflict = bool(directional["LONG"] and directional["SHORT"])
    reasons = []
    if not data_valid:
        reasons.append("Market data validity failed; directional advice is suppressed.")
    if invalid:
        reasons.append("Invalid report(s) excluded: " + ", ".join(sorted(invalid)) + ".")
    if directional_conflict:
        reasons.append("LONG and SHORT reports coexist; consensus is not treated as independent evidence.")
    if regime_conflict:
        reasons.append("Regime labels disagree across sources.")
    if risk_veto:
        reasons.append("Risk veto is active and overrides directional research.")
    if len(directional["LONG"]) + len(directional["SHORT"]) < minimum_directional:
        reasons.append("Insufficient valid directional reports.")
    if not families or "unclassified" in families:
        reasons.append("Evidence diversity is unknown or includes unclassified evidence.")
    if not reasons:
        reasons.append("No explicit conflict detected; this is not proof of signal quality.")

    veto = risk_veto or not data_valid
    count = len(directional["LONG"]) + len(directional["SHORT"])
    if veto or invalid or directional_conflict or regime_conflict or count < minimum_directional:
        level, status, recommendation = "HIGH", "BLOCKED", "HOLD"
    elif holds or "unclassified" in families:
        level, status, recommendation = "MEDIUM", "CAUTION", "HOLD"
    else:
        level, status, recommendation = "LOW", "REVIEW", "HOLD"

    return ConflictReport(
        status, recommendation, level, directional_conflict, regime_conflict, risk_veto,
        tuple(sorted(invalid)), tuple(sorted(directional["LONG"])), tuple(sorted(directional["SHORT"])),
        tuple(sorted(holds)), tuple(sorted(families)), tuple(reasons),
    )
