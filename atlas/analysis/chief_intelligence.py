"""Atlas Chief Intelligence: fail-closed final research decision layer.

This module synthesizes independently adjudicated evidence with explicit market,
strategy, mark-price and exchange-tier gates. It never authorizes live execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite

from atlas.trading.futures_risk import FuturesRiskReport
from atlas.trading.models import Direction

EXPECTED_SPECIALISTS = frozenset(
    {
        "market_regime",
        "trend_analysis",
        "technical_analysis",
        "price_action",
        "market_structure",
        "support_resistance",
        "volume_analysis",
        "order_flow",
        "open_interest",
        "funding_rate",
        "liquidation_analysis",
        "volatility",
        "sentiment",
        "risk_management",
        "portfolio_manager",
    }
)
TIMEFRAME_SECONDS = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "1d": 86400,
}


@dataclass(frozen=True, slots=True)
class ChiefDecision:
    symbol: str
    timeframe: str
    recommendation: str
    direction: str | None
    status: str
    evidence_strength_score: float
    confidence_scope: str
    entry: float | None
    stop_loss: float | None
    take_profit: float | None
    reward_risk_gross: float | None
    reward_risk_net_estimate: float | None
    quantity: float | None
    notional: float | None
    risk_quote: float | None
    generated_at: datetime
    expires_at: datetime | None
    supporting_evidence: tuple[str, ...]
    conflicting_evidence: tuple[str, ...]
    blockers: tuple[str, ...]
    execution_authorization: str = "NONE"
    scope: str = "Research/paper candidate only; never an order authorization."
    strategy_id: str | None = None
    strategy_version: str | None = None


def _positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) and number > 0 else None


def build_chief_decision(
    scan,
    risk_report: FuturesRiskReport | None,
    mark_data: object,
    *,
    now: datetime | None = None,
    fee_rate: float = 0.0005,
    slippage_rate: float = 0.0005,
    min_net_reward_risk: float = 1.5,
    strategy_id: str | None = None,
    strategy_version: str | None = None,
) -> ChiefDecision:
    """Produce BUY/SELL/HOLD/NO_TRADE only when every independent gate agrees."""
    if (strategy_id is None) != (strategy_version is None):
        raise ValueError("strategy_id and strategy_version must be supplied together")
    if strategy_id is not None and (not isinstance(strategy_id, str) or not strategy_id.strip() or not isinstance(strategy_version, str) or not strategy_version.strip()):
        raise ValueError("strategy identity must be non-empty strings")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Chief Intelligence clock must be timezone-aware")
    current = current.astimezone(UTC)
    blockers: list[str] = []
    if not isfinite(fee_rate) or not isfinite(slippage_rate) or fee_rate < 0 or slippage_rate < 0:
        raise ValueError("fee and slippage assumptions must be finite and non-negative")
    if not isfinite(min_net_reward_risk) or min_net_reward_risk <= 0:
        raise ValueError("minimum net reward/risk must be finite and positive")

    if scan is None:
        blockers.append("No market scan is available.")
        symbol, timeframe = "UNKNOWN", "UNKNOWN"
        final = None
        signal = None
        scenarios = None
        results = ()
        consensus = None
        data_allowed = False
    else:
        symbol = str(getattr(scan, "symbol", "UNKNOWN"))
        timeframe = str(getattr(scan, "timeframe", "UNKNOWN"))
        final = getattr(scan, "final_decision", None)
        signal = getattr(scan, "directional_signal", None)
        scenarios = getattr(scan, "scenarios", None)
        results = tuple(getattr(scan, "agent_results", ()))
        consensus = getattr(scan, "consensus", None)
        data_allowed = bool(getattr(getattr(scan, "data_quality", None), "allowed", False))
        if not data_allowed:
            blockers.append("Market Data Quality Gate is not PASS.")
        names = [getattr(item, "agent", None) for item in results]
        if len(results) != 15 or set(names) != EXPECTED_SPECIALISTS or len(set(names)) != 15:
            blockers.append("The exact 15-specialist roster is incomplete or duplicated.")
        if any(getattr(item, "veto", True) for item in results):
            blockers.append("At least one specialist has raised a veto.")
        if final is None or getattr(final, "status", None) != "DECIDED":
            blockers.append("Independent final adjudicator did not reach DECIDED.")
        final_side = getattr(final, "side", None)
        if final_side not in {"LONG", "SHORT"}:
            blockers.append("Final adjudicator has no directional decision.")
        consensus_side = getattr(getattr(consensus, "side", None), "value", None)
        if consensus_side not in {"LONG", "SHORT"} or consensus_side != final_side:
            blockers.append("Weighted consensus and independent adjudicator do not agree.")
        if not getattr(consensus, "eligible", False) or getattr(consensus, "veto", True):
            blockers.append("Weighted consensus is not eligible or has a veto.")
        signal_direction = getattr(signal, "direction", None)
        if signal_direction not in {Direction.LONG, Direction.SHORT}:
            blockers.append("Directional signal is unavailable.")
        elif signal_direction.value != final_side:
            blockers.append("Directional engine conflicts with final adjudicator.")
        if not getattr(signal, "valid", False):
            blockers.append("Directional signal failed validation.")
        if scenarios is None or getattr(scenarios, "setup_status", None) != "READY":
            blockers.append("No confirmed strategy setup is available.")
        elif getattr(getattr(scenarios, "candidate", None), "value", None) != final_side:
            blockers.append("Strategy candidate conflicts with final adjudicator.")

    if not isinstance(risk_report, FuturesRiskReport) or not risk_report.allowed:
        blockers.append("Fresh exchange mark-price and risk-tier report is missing or blocked.")
    else:
        if risk_report.status not in {"NORMAL", "WARNING"}:
            blockers.append(f"Futures risk status is {risk_report.status}, not NORMAL/WARNING.")
        tier_time = risk_report.tier_fetched_at
        if (
            not isinstance(tier_time, datetime)
            or tier_time.tzinfo is None
            or tier_time.utcoffset() is None
        ):
            blockers.append("Risk-tier report has no timezone-aware fetch timestamp.")
        else:
            tier_age = (current - tier_time.astimezone(UTC)).total_seconds()
            if tier_age < -5 or tier_age > risk_report.max_tier_age_seconds:
                blockers.append("Exchange risk-tier snapshot is stale or future-dated.")
        if scan is not None:
            direction = getattr(getattr(scan, "directional_signal", None), "direction", None)
            if risk_report.direction != direction:
                blockers.append("Futures risk direction does not match the strategy.")
            if str(risk_report.symbol).upper() != str(scan.symbol).upper():
                blockers.append("Futures risk symbol does not match the scan.")
        if (
            risk_report.mark_fetched_at is None
            or risk_report.mark_fetched_at.tzinfo is None
            or risk_report.mark_fetched_at.utcoffset() is None
        ):
            blockers.append("Risk report has no timezone-aware mark timestamp.")
        else:
            age = (current - risk_report.mark_fetched_at.astimezone(UTC)).total_seconds()
            if age < -5 or age > risk_report.max_mark_age_seconds:
                blockers.append("Risk report mark-price snapshot is stale or future-dated.")

    if not isinstance(mark_data, dict):
        blockers.append("Current mark-price payload is missing.")
    else:
        try:
            mark = _positive(mark_data.get("mark_price"))
            mark_time = datetime.fromisoformat(str(mark_data["timestamp"]))
            mark_symbol = str(mark_data.get("symbol", "")).upper()
        except (KeyError, TypeError, ValueError):
            mark, mark_time, mark_symbol = None, None, ""
        if (
            mark is None
            or mark_time is None
            or mark_time.tzinfo is None
            or mark_time.utcoffset() is None
        ):
            blockers.append("Current mark-price payload is invalid.")
        else:
            age = (current - mark_time.astimezone(UTC)).total_seconds()
            if age < -5 or age > 30:
                blockers.append("Current mark-price payload is stale or future-dated.")
            if scan is not None and mark_symbol != str(scan.symbol).upper():
                blockers.append("Mark-price instrument does not match the scan.")
            if isinstance(risk_report, FuturesRiskReport):
                if risk_report.mark_price is not None and abs(
                    mark - float(risk_report.mark_price)
                ) > max(1e-9, mark * 1e-8):
                    blockers.append(
                        "Mark price and Futures risk report do not describe the same snapshot."
                    )
                if risk_report.mark_fetched_at != mark_time:
                    blockers.append(
                        "Mark timestamp and Futures risk report do not describe the same snapshot."
                    )
                if risk_report.mark_price_source != mark_data.get("source"):
                    blockers.append("Mark-price source differs from the risk report.")

    entry = stop = target = gross_rr = net_rr = quantity = notional = risk_quote = None
    supporting = tuple(getattr(final, "evidence_for", ())) if final else ()
    conflicting = tuple(getattr(final, "evidence_against", ())) if final else ()
    if scan is not None and signal is not None and scenarios is not None:
        entry = _positive(getattr(signal, "entry_price", None))
        stop = _positive(getattr(signal, "stop_loss", None))
        target = _positive(getattr(signal, "take_profit", None))
        side = getattr(signal, "direction", None)
        plan = getattr(scenarios, "long" if side == Direction.LONG else "short", None)
        if entry is None or stop is None or target is None:
            blockers.append("Entry/stop/target levels are missing or non-positive.")
        elif side == Direction.LONG and not (stop < entry < target):
            blockers.append("LONG price levels have invalid ordering.")
        elif side == Direction.SHORT and not (target < entry < stop):
            blockers.append("SHORT price levels have invalid ordering.")
        else:
            gross_risk = abs(entry - stop)
            gross_reward = abs(target - entry)
            gross_rr = gross_reward / gross_risk
            round_trip_cost = 2.0 * entry * (fee_rate + slippage_rate)
            net_risk = gross_risk + round_trip_cost
            net_reward = gross_reward - round_trip_cost
            net_rr = net_reward / net_risk if net_reward > 0 else 0.0
            if net_rr < min_net_reward_risk:
                blockers.append(
                    f"Net reward/risk after estimated fees/slippage is {net_rr:.2f}:1; "
                    f"minimum is {min_net_reward_risk:.2f}:1."
                )
        quantity = _positive(getattr(plan, "quantity", None)) if plan is not None else None
        notional = _positive(getattr(plan, "notional", None)) if plan is not None else None
        risk_quote = _positive(getattr(plan, "risk_quote", None)) if plan is not None else None
        if quantity is None or notional is None or risk_quote is None:
            blockers.append("Validated fixed-notional scenario sizing is unavailable.")
        elif entry is not None and stop is not None and target is not None:
            for label, signal_level, plan_level in (
                ("entry", entry, getattr(plan, "entry", None)),
                ("stop loss", stop, getattr(plan, "stop_loss", None)),
                ("take profit", target, getattr(plan, "take_profit_2", None)),
            ):
                parsed_plan_level = _positive(plan_level)
                if parsed_plan_level is None or abs(parsed_plan_level - signal_level) > max(
                    1e-9, abs(signal_level) * 1e-8
                ):
                    blockers.append(f"Directional signal and scenario {label} levels do not match.")
            expected_notional = quantity * entry
            expected_risk = notional * abs(entry - stop) / entry
            if abs(notional - expected_notional) > max(1e-8, notional * 1e-6):
                blockers.append("Scenario quantity and notional are inconsistent.")
            if abs(risk_quote - expected_risk) > max(1e-8, risk_quote * 1e-6):
                blockers.append("Scenario risk-at-stop does not match the approved bracket.")

    if not blockers:
        direction_value = signal.direction.value
        recommendation = "BUY" if direction_value == "LONG" else "SELL"
        status = "PAPER_CANDIDATE"
        strength = min(
            max(0.0, min(1.0, float(final.confidence))),
            max(0.0, min(1.0, float(consensus.score))),
            max(0.0, min(1.0, float(signal.confidence))),
        )
        expires_at = current + timedelta(seconds=TIMEFRAME_SECONDS.get(timeframe, 300))
    else:
        direction_value = None
        recommendation = (
            "NO_TRADE"
            if any(
                phrase in " ".join(blockers).lower()
                for phrase in (
                    "gate",
                    "veto",
                    "risk",
                    "stale",
                    "missing",
                    "incomplete",
                    "invalid",
                    "conflict",
                    "blocked",
                    "not match",
                    "inconsistent",
                    "snapshot",
                    "fresh",
                )
            )
            else "HOLD"
        )
        status = "BLOCKED" if recommendation == "NO_TRADE" else "HOLD"
        strength = 0.0
        expires_at = None
        entry = stop = target = gross_rr = net_rr = quantity = notional = risk_quote = None

    return ChiefDecision(
        symbol=symbol,
        timeframe=timeframe,
        recommendation=recommendation,
        direction=direction_value,
        status=status,
        evidence_strength_score=round(strength, 4),
        confidence_scope="Heuristic evidence-strength score; NOT a calibrated probability.",
        entry=entry,
        stop_loss=stop,
        take_profit=target,
        reward_risk_gross=round(gross_rr, 4) if gross_rr is not None else None,
        reward_risk_net_estimate=round(net_rr, 4) if net_rr is not None else None,
        quantity=quantity,
        notional=notional,
        risk_quote=risk_quote,
        generated_at=current,
        expires_at=expires_at,
        supporting_evidence=supporting,
        conflicting_evidence=conflicting,
        blockers=tuple(blockers),
        strategy_id=strategy_id,
        strategy_version=strategy_version,
    )
