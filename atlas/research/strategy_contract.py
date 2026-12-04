"""Standardized, point-in-time strategy evaluation contract (research only).

This boundary normalizes existing signal primitives. It is deliberately isolated
from fleet dispatch, order construction, capital allocation, and exchange clients.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from types import MappingProxyType
from typing import Any, Callable, Mapping

from atlas.backtesting.strategies import StrategySignal, StrategySide


class StrategyContractError(ValueError):
    """The strategy input or output violates the research contract."""


@dataclass(frozen=True, slots=True)
class StrategyDefinition:
    strategy_id: str
    version: str
    feature_version: str
    evidence_families: tuple[str, ...]
    evaluator: Callable[[Mapping[str, Any]], StrategySignal]

    def __post_init__(self) -> None:
        for name in ("strategy_id", "version", "feature_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise StrategyContractError(f"{name} must be a non-empty string")
        if not callable(self.evaluator):
            raise StrategyContractError("evaluator must be callable")
        families = tuple(self.evidence_families)
        allowed = {"TREND", "OSCILLATOR", "STRUCTURE", "PRICE_ACTION", "VOLUME_FLOW", "DERIVATIVES"}
        if not families or len(set(families)) != len(families) or any(x not in allowed for x in families):
            raise StrategyContractError("evidence_families must be unique supported families")
        object.__setattr__(self, "evidence_families", families)


@dataclass(frozen=True, slots=True)
class StrategyEvaluation:
    strategy_id: str
    strategy_version: str
    feature_version: str
    as_of: str
    data_timestamp: str
    dataset_fingerprint: str
    side: str
    confidence: float
    regime: str
    reasons: tuple[str, ...]
    evidence_families: tuple[str, ...]
    output_fingerprint: str
    status: str = "RESEARCH_ONLY"
    execution_authorized: bool = False


def _aware_timestamp(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise StrategyContractError(f"{name} must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StrategyContractError(f"{name} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise StrategyContractError(f"{name} must be timezone-aware")
    return parsed


def _fingerprint(payload: Mapping[str, Any]) -> str:
    try:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise StrategyContractError("Evaluation output is not canonical-JSON serializable") from exc
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def evaluate_strategy(definition: StrategyDefinition, feature_snapshot: Mapping[str, Any]) -> StrategyEvaluation:
    """Evaluate one strategy against a provenance-stamped, point-in-time feature snapshot."""
    if not isinstance(definition, StrategyDefinition):
        raise TypeError("definition must be a StrategyDefinition")
    if not isinstance(feature_snapshot, Mapping):
        raise StrategyContractError("feature_snapshot must be a mapping")
    required = ("as_of", "data_timestamp", "dataset_fingerprint", "feature_version")
    missing = [key for key in required if key not in feature_snapshot]
    if missing:
        raise StrategyContractError("Missing snapshot provenance: " + ", ".join(missing))
    as_of = _aware_timestamp(feature_snapshot["as_of"], "as_of")
    data_timestamp = _aware_timestamp(feature_snapshot["data_timestamp"], "data_timestamp")
    if data_timestamp > as_of:
        raise StrategyContractError("Future-dated market data is not allowed")
    fingerprint = feature_snapshot["dataset_fingerprint"]
    if (not isinstance(fingerprint, str) or len(fingerprint) != 64
            or any(ch not in "0123456789abcdef" for ch in fingerprint.lower())):
        raise StrategyContractError("dataset_fingerprint must be a SHA-256 hex digest")
    if feature_snapshot["feature_version"] != definition.feature_version:
        raise StrategyContractError("Feature version does not match strategy definition")

    context = {k: v for k, v in feature_snapshot.items() if k not in required}
    try:
        signal = definition.evaluator(MappingProxyType(context))
    except Exception as exc:
        raise StrategyContractError(f"Strategy evaluation failed: {type(exc).__name__}") from exc
    if not isinstance(signal, StrategySignal):
        raise StrategyContractError("Evaluator must return StrategySignal")
    if signal.side not in (StrategySide.LONG, StrategySide.SHORT, StrategySide.HOLD):
        raise StrategyContractError("Unsupported strategy side")
    if isinstance(signal.confidence, bool) or not isinstance(signal.confidence, (int, float)):
        raise StrategyContractError("Signal confidence must be numeric")
    confidence = float(signal.confidence)
    if not isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        raise StrategyContractError("Signal confidence must be finite and in [0, 1]")
    if not isinstance(signal.regime, str) or not signal.regime.strip():
        raise StrategyContractError("Signal regime must be non-empty")
    if not isinstance(signal.reasons, tuple) or any(not isinstance(x, str) or not x.strip() for x in signal.reasons):
        raise StrategyContractError("Signal reasons must be a tuple of non-empty strings")

    payload = {
        "strategy_id": definition.strategy_id,
        "strategy_version": definition.version,
        "feature_version": definition.feature_version,
        "as_of": as_of.isoformat(),
        "data_timestamp": data_timestamp.isoformat(),
        "dataset_fingerprint": fingerprint.lower(),
        "side": signal.side.value,
        "confidence": confidence,
        "regime": signal.regime,
        "reasons": list(signal.reasons),
        "evidence_families": list(definition.evidence_families),
    }
    return StrategyEvaluation(
        strategy_id=definition.strategy_id,
        strategy_version=definition.version,
        feature_version=definition.feature_version,
        as_of=payload["as_of"], data_timestamp=payload["data_timestamp"],
        dataset_fingerprint=fingerprint.lower(), side=signal.side.value,
        confidence=confidence, regime=signal.regime, reasons=signal.reasons,
        evidence_families=definition.evidence_families,
        output_fingerprint=_fingerprint(payload),
    )
