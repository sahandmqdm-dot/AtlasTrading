"""Research-only signal conflict and early-warning diagnostics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite

from atlas.agents.base import AgentResult, SignalSide


@dataclass(frozen=True, slots=True)
class EarlyWarningReport:
    long_votes: int
    short_votes: int
    hold_votes: int
    active_specialists: int
    expected_specialists: int
    participation_rate: float
    directional_conflict: float
    conflict_index: float
    dominant_side: str
    dominant_share: float
    consensus_fragility: float
    confidence_weakening: bool
    prior_dominant_share: float | None
    regime_changed: bool | None
    timeframe_conflict: bool | None
    alerts: tuple[str, ...]
    severity: str
    scope: str = (
        "Descriptive diagnostics only; no predictive probability and no order authorization."
    )


def audit_early_warning(
    results: Sequence[AgentResult],
    *,
    expected_specialists: int = 15,
    prior_results: Sequence[AgentResult] | None = None,
    current_regime: str | None = None,
    prior_regime: str | None = None,
    timeframe_sides: Mapping[str, str] | None = None,
) -> EarlyWarningReport:
    if (
        isinstance(expected_specialists, bool)
        or not isinstance(expected_specialists, int)
        or expected_specialists < 1
    ):
        raise ValueError("expected_specialists must be a positive integer")
    names = [r.agent for r in results]
    if any(not isinstance(n, str) or not n.strip() for n in names) or len(names) != len(set(names)):
        raise ValueError("agent names must be non-empty and unique")
    for r in results:
        if not isfinite(r.score) or not 0 <= r.score <= 1:
            raise ValueError("agent scores must be finite and within [0, 1]")
    directional = [
        r
        for r in results
        if r.eligible
        and not r.veto
        and r.side in (SignalSide.LONG, SignalSide.SHORT)
        and r.score > 0
    ]
    longs = sum(r.side == SignalSide.LONG for r in directional)
    shorts = sum(r.side == SignalSide.SHORT for r in directional)
    holds = sum(r.side == SignalSide.HOLD for r in results)
    active = len(directional)
    participation = active / expected_specialists
    conflict = min(longs, shorts) / max(1, active)
    # Normalized conflict index: 0 means unanimous directional votes; 1 means equal split.
    conflict_index = (2.0 * min(longs, shorts) / active) if active else 0.0
    if longs > shorts:
        side = "LONG"
        dominant = longs / max(1, active)
    elif shorts > longs:
        side = "SHORT"
        dominant = shorts / max(1, active)
    elif active:
        side = "MIXED"
        dominant = 0.5
    else:
        side = "NONE"
        dominant = 0.0
    fragility = 1.0 - dominant if active else 1.0
    prior_share = None
    weakening = False
    if prior_results is not None:
        p = [
            r
            for r in prior_results
            if r.eligible
            and not r.veto
            and r.side in (SignalSide.LONG, SignalSide.SHORT)
            and r.score > 0
        ]
        pl = sum(r.side == SignalSide.LONG for r in p)
        ps = sum(r.side == SignalSide.SHORT for r in p)
        prior_share = max(pl, ps) / max(1, len(p)) if p else 0.0
        weakening = prior_share - dominant >= 0.15 or (len(p) - active) >= 3
    regime_changed = (
        None if current_regime is None or prior_regime is None else current_regime != prior_regime
    )
    tf_conflict = None
    if timeframe_sides is not None:
        valid = {
            v.upper()
            for v in timeframe_sides.values()
            if isinstance(v, str) and v.upper() in {"LONG", "SHORT"}
        }
        tf_conflict = len(valid) > 1
    alerts = []
    if active < expected_specialists * 0.5:
        alerts.append(
            f"Low specialist participation: {active}/{expected_specialists} "
            "directional contributors."
        )
    if longs and shorts:
        alerts.append(f"Directional conflict: {longs} LONG vs {shorts} SHORT votes.")
    if active and dominant < 0.7:
        alerts.append(f"Consensus is fragile: dominant side share is {dominant:.0%}.")
    if weakening:
        alerts.append(
            "Consensus evidence weakened versus prior snapshot (share drop or contributor loss)."
        )
    if regime_changed:
        alerts.append(f"Market regime changed: {prior_regime} -> {current_regime}.")
    if tf_conflict:
        alerts.append("Multi-timeframe directional conflict detected.")
    vetoes = [r.agent for r in results if r.veto]
    if vetoes:
        alerts.append("Risk/data veto active: " + ", ".join(vetoes))
    if not alerts:
        alerts.append("No early-warning condition detected by current descriptive checks.")
    severe = (
        bool(vetoes)
        or active < expected_specialists * 0.35
        or (tf_conflict is True and conflict >= 0.3)
    )
    elevated = (
        bool(longs and shorts)
        or dominant < 0.7
        or weakening
        or regime_changed is True
        or tf_conflict is True
    )
    severity = "CRITICAL" if severe else "WARNING" if elevated else "NORMAL"
    return EarlyWarningReport(
        longs,
        shorts,
        holds,
        active,
        expected_specialists,
        round(participation, 4),
        round(conflict, 4),
        round(conflict_index, 4),
        side,
        round(dominant, 4),
        round(fragility, 4),
        weakening,
        prior_share,
        regime_changed,
        tf_conflict,
        tuple(alerts),
        severity,
    )
