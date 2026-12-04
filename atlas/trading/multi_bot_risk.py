"""Central multi-bot risk budget checks for paper trading; no execution interfaces."""
from __future__ import annotations
from dataclasses import dataclass
from math import isfinite
from collections.abc import Sequence


@dataclass(frozen=True, slots=True)
class BotAllocation:
    bot_id: str
    symbol: str
    direction: str
    notional: float
    risk_budget: float
    stop_distance_pct: float

@dataclass(frozen=True, slots=True)
class MultiBotRiskReport:
    allowed: bool
    gross_notional: float
    net_directional_notional: float
    total_risk_at_stops: float
    per_bot_notional: tuple[tuple[str, float], ...]
    per_symbol_notional: tuple[tuple[str, float], ...]
    reasons: tuple[str, ...]

def assess_multi_bot_risk(
    allocations: Sequence[BotAllocation], *, max_gross_notional: float = 1000.0,
    max_net_directional_notional: float = 600.0, max_total_stop_risk: float = 30.0,
    max_bot_notional: float = 300.0, max_symbol_notional: float = 400.0,
) -> MultiBotRiskReport:
    """Aggregate allocations, including bot stacking on the same symbol.


    Notional and stop risk are quote-currency values. The caller must supply
    consistent sizing/price/stop data. Unknown correlation is not modeled here.
    """
    limits = (max_gross_notional, max_net_directional_notional, max_total_stop_risk,
              max_bot_notional, max_symbol_notional)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(float(v)) or float(v) <= 0 for v in limits):
        raise ValueError("risk limits must be finite positive numbers")
    gross_limit, net_limit, stop_limit, bot_limit, symbol_limit = map(float, limits)
    reasons: list[str] = []
    seen_ids: set[str] = set()
    bot_totals: dict[str, float] = {}
    symbol_totals: dict[str, float] = {}
    gross = net = stop_risk = 0.0
    for a in allocations:
        if not isinstance(a.bot_id, str) or not a.bot_id.strip() or not isinstance(a.symbol, str) or not a.symbol.strip():
            raise ValueError("bot_id and symbol are required")
        bot = a.bot_id.strip()
        symbol = a.symbol.strip().upper()
        direction = a.direction.strip().upper() if isinstance(a.direction, str) else ""
        if direction not in {"LONG", "SHORT"}:
            raise ValueError("direction must be LONG or SHORT")
        vals = (a.notional, a.risk_budget, a.stop_distance_pct)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(float(v)) for v in vals):
            raise ValueError("allocation numbers must be finite")
        notional, budget, distance = map(float, vals)
        if notional <= 0 or budget <= 0 or not 0 < distance <= 100:
            raise ValueError("notional and risk budget must be positive; stop distance in (0,100]")
        if budget > notional:
            raise ValueError("risk budget cannot exceed notional")
        gross += notional
        net += notional if direction == "LONG" else -notional
        stop_risk += notional * distance / 100
        bot_totals[bot] = bot_totals.get(bot, 0.0) + notional
        symbol_totals[symbol] = symbol_totals.get(symbol, 0.0) + notional
        # Per-allocation stop risk must not exceed its declared budget.
        if notional * distance / 100 > budget:
            reasons.append(f"{bot}:{symbol} stop-risk exceeds bot allocation budget")
    if gross > gross_limit: reasons.append("total gross notional limit exceeded")
    if abs(net) > net_limit: reasons.append("net directional exposure limit exceeded")
    if stop_risk > stop_limit: reasons.append("total stop-risk budget exceeded")
    for bot, amount in bot_totals.items():
        if amount > bot_limit: reasons.append(f"bot notional limit exceeded: {bot}")
    for symbol, amount in symbol_totals.items():
        if amount > symbol_limit: reasons.append(f"symbol concentration limit exceeded: {symbol}")
    return MultiBotRiskReport(not reasons, gross, net, stop_risk,
        tuple(sorted(bot_totals.items())), tuple(sorted(symbol_totals.items())), tuple(reasons))
