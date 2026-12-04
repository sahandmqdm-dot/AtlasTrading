"""Market regime classification based on indicator state and recent volatility."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from typing import Any


from .indicators import IndicatorSnapshot


@dataclass(frozen=True, slots=True)
class RegimeSnapshot:
    regime: str
    trend_direction: str
    trend_strength: str
    volatility: str
    compression: bool
    expansion: bool
    confidence: float
    notes: tuple[str, ...]
    baseline_atr_pct: float | None = None
    recent_atr_pct: float | None = None
    atr_ratio: float | None = None
    advisory_only: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_regime(
    ind: IndicatorSnapshot, *, atr_pct_history: tuple[float, ...] = ()
) -> RegimeSnapshot:
    """Classify trend/volatility and report recent ATR against a prior baseline.



    ATR history is expected to contain percentage values in chronological order.
    Only the last three values form the recent window; earlier values are baseline.
    """
    if not isinstance(atr_pct_history, (tuple, list)):
        raise ValueError("ATR history must be a tuple or list of numeric values")
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(float(value))
        or value < 0
        for value in atr_pct_history
    ):
        raise ValueError("ATR history must contain finite non-negative numbers")
    if not isfinite(float(ind.adx_14)) or not isfinite(float(ind.plus_di_14)) or not isfinite(float(ind.minus_di_14)):
        raise ValueError("ADX and DI values must be finite")
    if ind.adx_14 < 0 or ind.plus_di_14 < 0 or ind.minus_di_14 < 0:
        raise ValueError("ADX and DI values cannot be negative")

    trend = (
        "UP" if ind.plus_di_14 > ind.minus_di_14
        else "DOWN" if ind.minus_di_14 > ind.plus_di_14
        else "UNDEFINED"
    )
    strength = "STRONG" if ind.adx_14 >= 25 else "WEAK"
    vol = ind.volatility_regime
    compressed = expanded = False
    baseline = recent = ratio = None
    if len(atr_pct_history) >= 10:
        baseline_values = atr_pct_history[:-3]
        baseline = sum(float(v) for v in baseline_values) / len(baseline_values)
        recent = sum(float(v) for v in atr_pct_history[-3:]) / 3
        ratio = recent / baseline if baseline > 0 else None
        compressed = baseline > 0 and recent <= baseline * 0.75
        expanded = baseline > 0 and recent >= baseline * 1.5

    # Prioritize observable volatility state over trend strength: extreme volatility
    # can invalidate otherwise strong directional readings for execution purposes.
    if expanded or vol == "HIGH":
        regime = "VOLATILITY_EXPANSION"
    elif compressed:
        regime = "VOLATILITY_COMPRESSION"
    elif strength == "STRONG" and trend != "UNDEFINED":
        regime = f"TRENDING_{trend}"
    else:
        regime = "RANGE_OR_UNCLEAR"
    confidence = min(
        1.0,
        max(
            0.0,
            (ind.adx_14 / 50) * 0.65
            + (0.25 if trend != "UNDEFINED" else 0)
            + (0.1 if compressed or expanded else 0),
        ),
    )
    notes = (
        f"DI direction={trend}",
        f"ADX={ind.adx_14:.2f}",
        f"ATR regime={vol}",
        f"compression={compressed}; expansion={expanded}",
        f"recent/baseline ATR% ratio={ratio:.3f}" if ratio is not None else "ATR ratio unavailable (insufficient history or zero baseline)",
    )
    return RegimeSnapshot(
        regime,
        trend,
        strength,
        vol,
        compressed,
        expanded,
        round(confidence, 3),
        notes,
        round(baseline, 6) if baseline is not None else None,
        round(recent, 6) if recent is not None else None,
        round(ratio, 4) if ratio is not None else None,
    )
