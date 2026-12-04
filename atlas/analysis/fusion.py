"""Explainable indicator fusion; correlated price-derived signals are not counted as independent votes."""
from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Any
from .indicators import IndicatorSnapshot


@dataclass(frozen=True, slots=True)
class FusionSnapshot:
    score: float
    bias: str
    components: dict[str, float]
    conflict: str
    notes: tuple[str, ...]
    advisory_only: bool = True
    def to_dict(self) -> dict[str, Any]: return asdict(self)


def fuse_indicators(snapshot: IndicatorSnapshot) -> FusionSnapshot:
    # Group evidence by its dimension: momentum, trend, volatility.
    momentum = 0.0
    if snapshot.rsi_14 >= 60: momentum += 0.5
    elif snapshot.rsi_14 <= 40: momentum -= 0.5
    if snapshot.macd_histogram > 0: momentum += 0.5
    elif snapshot.macd_histogram < 0: momentum -= 0.5
    trend = 0.0
    if snapshot.adx_14 >= 20:
        if snapshot.plus_di_14 > snapshot.minus_di_14: trend = 1.0
        elif snapshot.minus_di_14 > snapshot.plus_di_14: trend = -1.0
    # Volatility is a quality/risk modifier, not a direction vote.
    vol_factor = 0.75 if snapshot.volatility_regime == 'HIGH' else 1.0
    score = max(-100.0, min(100.0, (momentum * 0.55 + trend * 0.45) * 100 * vol_factor))
    bias = 'LONG_BIAS' if score >= 25 else 'SHORT_BIAS' if score <= -25 else 'NO_CLEAR_EDGE'
    conflict = 'HIGH' if momentum and trend and (momentum > 0) != (trend > 0) else 'LOW'
    notes=(f"Momentum group={momentum:+.2f}", f"Trend group={trend:+.2f}; ADX={snapshot.adx_14:.1f}", f"Volatility modifier={vol_factor:.2f}; not directional")
    return FusionSnapshot(round(score,2),bias,{'momentum':momentum,'trend':trend,'volatility_factor':vol_factor},conflict,notes)
