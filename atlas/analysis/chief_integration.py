"""Build the mobile dashboard's Chief decision from one validated Futures snapshot."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from atlas.analysis.chief_intelligence import ChiefDecision, build_chief_decision
from atlas.trading.futures_risk import FuturesRiskInput, FuturesRiskReport, assess_futures_position_risk
from atlas.trading.models import Direction


def evaluate_mobile_chief(
    scan: Any,
    *,
    risk_validated: bool,
    mark_price: float | None,
    mark_timestamp: datetime | None,
    risk_tiers: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    risk_tiers_fetched_at: datetime | None,
    symbol: str,
    now: datetime | None = None,
    strategy_id: str | None = None,
    strategy_version: str | None = None,
) -> tuple[ChiefDecision, FuturesRiskReport | None, dict[str, Any] | None]:
    """Evaluate Chief Intelligence; missing or incoherent risk inputs fail closed.

    Position size is taken from the scenario plan (not wallet balance). Only the
    Bybit linear snapshot that passed FuturesSnapshotGate can supply this risk input.
    """
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Chief integration clock must be timezone-aware")
    risk_report: FuturesRiskReport | None = None
    mark_data: dict[str, Any] | None = None

    if (
        risk_validated
        and isinstance(mark_price, (int, float))
        and not isinstance(mark_price, bool)
        and mark_price > 0
        and isinstance(mark_timestamp, datetime)
        and mark_timestamp.tzinfo is not None
        and mark_timestamp.utcoffset() is not None
        and isinstance(risk_tiers_fetched_at, datetime)
        and risk_tiers_fetched_at.tzinfo is not None
        and risk_tiers_fetched_at.utcoffset() is not None
        and scan is not None
        and getattr(scan, "scenarios", None) is not None
    ):
        signal = getattr(scan, "directional_signal", None)
        direction = getattr(signal, "direction", None)
        if direction in {Direction.LONG, Direction.SHORT}:
            plan = scan.scenarios.long if direction == Direction.LONG else scan.scenarios.short
            entry = float(plan.entry)
            quantity = float(plan.quantity)
            mark_notional = float(mark_price) * quantity
            tier = next((row for row in risk_tiers if
                float(row["min_notional"]) <= mark_notional <= float(row["max_notional"])), None)
            if tier is not None:
                risk_report = assess_futures_position_risk(FuturesRiskInput(
                    symbol=symbol,
                    direction=direction,
                    entry_price=entry,
                    mark_price=float(mark_price),
                    quantity=quantity,
                    leverage=1.0,
                    maintenance_margin_rate=float(tier["maintenance_margin_rate"]),
                    tier_source=str(tier["source"]),
                    tier_fetched_at=risk_tiers_fetched_at,
                    tier_symbol=symbol,
                    max_leverage=float(tier["max_leverage"]),
                    mark_price_source="bybit",
                    mark_fetched_at=mark_timestamp,
                    max_mark_age_seconds=30,
                    max_tier_age_seconds=900,
                    maintenance_margin_deduction=float(tier.get("maintenance_margin_deduction", 0)),
                    taker_fee_rate=0.0005,
                ))
                mark_data = {
                    "symbol": symbol,
                    "mark_price": float(mark_price),
                    "timestamp": mark_timestamp.isoformat(),
                    "source": "bybit",
                }

    decision = build_chief_decision(scan, risk_report, mark_data, now=current,
                                    strategy_id=strategy_id, strategy_version=strategy_version)
    return decision, risk_report, mark_data
