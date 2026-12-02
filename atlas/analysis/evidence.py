"""Regime-aware evidence aggregation with source-independence discounting."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class Evidence:
    name: str
    direction: int  # -1 bearish, 0 neutral, +1 bullish
    strength: float  # 0..1
    quality: float  # 0..1
    source_group: str  # shared source group prevents double counting
    regime: str = "any"


@dataclass(frozen=True, slots=True)
class EvidenceSummary:
    direction: str
    score: float
    confidence: float
    conflict: float
    effective_evidence_count: float
    accepted: bool
    reasons: tuple[str, ...]


def aggregate_evidence(
    items: list[Evidence],
    *,
    current_regime: str,
    min_confidence: float = 0.60,
    max_conflict: float = 0.45,
) -> EvidenceSummary:
    if not isinstance(current_regime, str) or not current_regime.strip():
        raise ValueError("current_regime must be a non-empty string")
    if not isfinite(min_confidence) or not 0 <= min_confidence <= 1:
        raise ValueError("min_confidence must be finite and between 0 and 1")
    if not isfinite(max_conflict) or not 0 <= max_conflict <= 0.5:
        raise ValueError("max_conflict must be finite and between 0 and 0.5")

    reasons: list[str] = []
    eligible: list[Evidence] = []
    for evidence in items:
        if not isinstance(evidence.name, str) or not evidence.name.strip():
            reasons.append("evidence: invalid name")
            continue
        if (
            isinstance(evidence.direction, bool)
            or not isinstance(evidence.direction, int)
            or evidence.direction not in (-1, 0, 1)
        ):
            reasons.append(f"{evidence.name}: invalid direction")
            continue
        if not isinstance(evidence.source_group, str) or not evidence.source_group.strip():
            reasons.append(f"{evidence.name}: invalid source group")
            continue
        if not isinstance(evidence.regime, str) or not evidence.regime.strip():
            reasons.append(f"{evidence.name}: invalid regime")
            continue
        numeric = (evidence.strength, evidence.quality)
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            or not 0 <= value <= 1
            for value in numeric
        ):
            reasons.append(f"{evidence.name}: invalid strength/quality")
            continue
        if evidence.regime not in ("any", current_regime):
            continue
        if evidence.direction and evidence.strength and evidence.quality:
            eligible.append(evidence)

    # Only the strongest signal within each source group contributes.
    groups: dict[str, tuple[Evidence, float]] = {}
    for evidence in eligible:
        weight = evidence.strength * evidence.quality
        previous = groups.get(evidence.source_group)
        if previous is None or weight > previous[1]:
            groups[evidence.source_group] = (evidence, weight)

    if not groups:
        return EvidenceSummary(
            "HOLD", 0.0, 0.0, 0.0, 0.0, False,
            tuple(reasons + ["no qualified independent evidence"]),
        )

    bullish = sum(weight for evidence, weight in groups.values() if evidence.direction > 0)
    bearish = sum(weight for evidence, weight in groups.values() if evidence.direction < 0)
    total = bullish + bearish
    score = (bullish - bearish) / total if total else 0.0
    conflict = min(bullish, bearish) / total if total else 0.0
    direction = "LONG" if score > 0 else ("SHORT" if score < 0 else "HOLD")

    count = len(groups)
    confidence = min(1.0, abs(score) * (1.0 - conflict) * min(1.0, count / 3))
    accepted = direction != "HOLD" and confidence >= min_confidence and conflict <= max_conflict
    if conflict > max_conflict:
        reasons.append("cross-source directional conflict exceeds threshold")
    if confidence < min_confidence:
        reasons.append("confidence below acceptance threshold")
    if not accepted:
        direction = "HOLD"

    return EvidenceSummary(
        direction, score, confidence, conflict, float(count), accepted, tuple(reasons)
    )
