"""Independent final adjudicator for specialist reports (research-only)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from atlas.agents.base import AgentResult, SignalSide


@dataclass(frozen=True, slots=True)
class AdjudicatorDecision:
    side: str
    confidence: float
    status: str
    evidence_for: tuple[str, ...]
    evidence_against: tuple[str, ...]
    report: tuple[tuple[str, str, float, tuple[str, ...]], ...]
    reasoning: tuple[str, ...]
    scope: str = "Independent deterministic adjudication, not order authorization."


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _numeric_direction(value: Any) -> str | None:
    number = _finite_number(value)
    if number is None or number == 0:
        return None
    return "LONG" if number > 0 else "SHORT"


def _categorical_direction(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized in {"bullish", "long", "up", "uptrend"}:
        return "LONG"
    if normalized in {"bearish", "short", "down", "downtrend"}:
        return "SHORT"
    return None


def adjudicate(results: tuple[AgentResult, ...], context: dict[str, Any]) -> AdjudicatorDecision:
    """Judge evidence by families and context, not the orchestrator vote tally."""
    if not isinstance(context, dict):
        return AdjudicatorDecision(
            "HOLD", 0.0, "REJECTED", (), (), (), ("Malformed market context.",)
        )
    if any(
        not isinstance(r, AgentResult)
        or not isinstance(r.agent, str)
        or not r.agent.strip()
        or not isinstance(r.side, SignalSide)
        or not isinstance(r.eligible, bool)
        or not isinstance(r.veto, bool)
        or not isinstance(r.reasons, tuple)
        or any(not isinstance(reason, str) for reason in r.reasons)
        for r in results
    ):
        return AdjudicatorDecision(
            "HOLD", 0.0, "REJECTED", (), (), (), ("Malformed specialist report.",)
        )
    names = [r.agent.strip().casefold() for r in results]
    if len(names) != len(set(names)):
        return AdjudicatorDecision(
            "HOLD", 0.0, "REJECTED", (), (), (), ("Duplicate specialist reports.",)
        )
    if any(
        isinstance(r.score, bool)
        or _finite_number(r.score) is None
        or not 0 <= r.score <= 1
        or (r.eligible and (r.side == SignalSide.HOLD or r.score <= 0))
        for r in results
    ):
        return AdjudicatorDecision(
            "HOLD", 0.0, "REJECTED", (), (), (), ("Malformed specialist score or eligibility.",)
        )
    report = tuple((r.agent, r.side.value, float(r.score), r.reasons) for r in results)
    vetoes = tuple(f"{r.agent}: {'; '.join(r.reasons)}" for r in results if r.veto)
    if vetoes:
        return AdjudicatorDecision(
            "HOLD", 0.0, "VETO", (), vetoes, report, ("Safety veto overrides direction.",)
        )

    families = {
        "trend": ("market_regime", "trend_analysis", "volatility"),
        "momentum": ("technical_analysis",),
        "structure": ("price_action", "market_structure", "support_resistance"),
        "flow": ("volume_analysis", "order_flow"),
        "derivatives": ("open_interest", "funding_rate", "liquidation_analysis"),
        "sentiment": ("sentiment",),
    }
    eligible = {
        r.agent: r for r in results if r.eligible and r.side in (SignalSide.LONG, SignalSide.SHORT)
    }
    family_sides = {}
    for family, members in families.items():
        sides = [eligible[m].side.value for m in members if m in eligible]
        long_ratio = sides.count("LONG") / len(sides) if sides else 0
        short_ratio = sides.count("SHORT") / len(sides) if sides else 0
        if long_ratio >= 0.60 and long_ratio > short_ratio:
            family_sides[family] = "LONG"
        elif short_ratio >= 0.60 and short_ratio > long_ratio:
            family_sides[family] = "SHORT"

    # Independent market facts confirm or contradict family conclusions.
    fast = _finite_number(context.get("ema_fast"))
    slow = _finite_number(context.get("ema_slow"))
    ema_direction = (
        ("LONG" if fast > slow else "SHORT" if fast < slow else None)
        if fast is not None and slow is not None
        else None
    )
    breakout_up = context.get("breakout_up") is True
    breakout_down = context.get("breakout_down") is True
    facts = {
        "EMA alignment": ema_direction,
        "20-period momentum": _numeric_direction(context.get("momentum_20_pct")),
        "MACD": _numeric_direction(context.get("macd_histogram")),
        "breakout": "LONG"
        if breakout_up and not breakout_down
        else "SHORT"
        if breakout_down and not breakout_up
        else None,
        "price action": _categorical_direction(context.get("price_action_signal")),
        "structure": _categorical_direction(context.get("market_structure")),
        "volume": (
            _categorical_direction(context.get("volume_direction"))
            if context.get("volume_confirmation") is True
            else None
        ),
    }
    long_families = sum(side == "LONG" for side in family_sides.values())
    short_families = sum(side == "SHORT" for side in family_sides.values())
    long_facts = sum(side == "bullish" or side == "LONG" for side in facts.values())
    short_facts = sum(side == "bearish" or side == "SHORT" for side in facts.values())
    candidate = (
        "LONG"
        if long_families > short_families
        else "SHORT"
        if short_families > long_families
        else "HOLD"
    )
    margin = abs(long_families - short_families)
    confirmation = (
        "LONG" if long_facts > short_facts else "SHORT" if short_facts > long_facts else "HOLD"
    )
    decided = candidate in ("LONG", "SHORT") and margin >= 2 and candidate == confirmation
    side = candidate if decided else "HOLD"
    status = "DECIDED" if decided else "INCONCLUSIVE"
    confidence = (
        min(0.90, 0.50 + 0.08 * margin + 0.04 * min(4, max(long_facts, short_facts)))
        if decided
        else 0.0
    )
    supports = tuple(
        [f"Evidence family {k} supports {v}" for k, v in family_sides.items() if v == side]
        + [f"Market fact {k} supports {v}" for k, v in facts.items() if v == side]
    )
    opposes = tuple(
        [f"Evidence family {k} supports {v}" for k, v in family_sides.items() if v != side]
        + [f"Market fact {k} supports {v}" for k, v in facts.items() if v and v != side]
    )
    reasoning = (
        f"Families: LONG={long_families}, SHORT={short_families}.",
        f"Context: LONG={long_facts}, SHORT={short_facts}, direction={confirmation}.",
        "Decision requires a two-family margin plus context confirmation; otherwise HOLD.",
        "Orchestrator weighted vote is not used by this adjudicator.",
    )
    return AdjudicatorDecision(
        side, round(confidence, 4), status, supports, opposes, report, reasoning
    )
