"""Signal-router to independent bot ledgers, paper-only with portfolio risk preflight."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
import sqlite3

from atlas.agents.fleet_router import CentralSignalRouter, CentralSignal, Direction, BotSignalDelivery
from atlas.trading.bot_ledger import BotLedger
from atlas.trading.multi_bot_risk import BotAllocation, assess_multi_bot_risk


@dataclass(frozen=True, slots=True)
class FleetPaperResult:
    deliveries: tuple[BotSignalDelivery, ...]
    opened: tuple[tuple[str, str, float, float], ...]
    blocked_reason: str | None
    risk_report: object | None


class PaperFleetCoordinator:
    """Coordinates paper signal delivery and opens per-bot paper positions only.

    It deliberately has no exchange client or live-order path. Callers provide
    validated mark price, quantities, and risk budget. Portfolio preflight is
    performed for existing positions plus all proposed allocations atomically.
    """
    def __init__(self, router: CentralSignalRouter, ledger: BotLedger, *,
                 max_gross_notional: float = 1000.0,
                 max_net_directional_notional: float = 600.0,
                 max_total_stop_risk: float = 30.0,
                 max_bot_notional: float = 300.0,
                 max_symbol_notional: float = 400.0):
        self.router, self.ledger = router, ledger
        self.limits = dict(max_gross_notional=max_gross_notional,
                          max_net_directional_notional=max_net_directional_notional,
                          max_total_stop_risk=max_total_stop_risk,
                          max_bot_notional=max_bot_notional,
                          max_symbol_notional=max_symbol_notional)

    def process(self, signal: CentralSignal, *, price: float,
                quantities: dict[str, float], risk_budgets: dict[str, float],
                stop_distance_pct: float, now: datetime | None = None) -> FleetPaperResult:
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not isfinite(float(price)) or price <= 0:
            raise ValueError("price must be finite and positive")
        if isinstance(stop_distance_pct, bool) or not isinstance(stop_distance_pct, (int, float)) or not isfinite(float(stop_distance_pct)) or not 0 < stop_distance_pct <= 100:
            raise ValueError("stop_distance_pct must be in (0,100]")
        if not isinstance(quantities, dict) or not isinstance(risk_budgets, dict):
            raise ValueError("quantities and risk_budgets must be mappings")

        deliveries = self.router.route(signal, now=now)
        eligible = [d for d in deliveries if d.status == "ROUTED_PAPER_SIGNAL"]
        profiles = {p.bot_id: p for p in self.router.profiles()}
        proposed = []
        for d in eligible:
            qty = quantities.get(d.bot_id)
            budget = risk_budgets.get(d.bot_id)
            if isinstance(qty, bool) or not isinstance(qty, (int, float)) or not isfinite(float(qty)) or qty <= 0:
                continue
            if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not isfinite(float(budget)) or budget <= 0:
                continue
            proposed.append(BotAllocation(d.bot_id, signal.symbol, signal.direction.value,
                                        float(qty) * float(price), float(budget),
                                        float(stop_distance_pct)))

        # Include currently open paper exposure in central risk checks.
        existing = []
        for pos in self.ledger.open_positions():
            n = float(pos["quantity"]) * float(pos["entry_price"])
            existing.append(BotAllocation(pos["bot_id"], pos["symbol"], pos["direction"],
                                         n, max(n, 0.01), 1.0))
        combined = existing + proposed
        report = assess_multi_bot_risk(combined, **self.limits)
        if not report.allowed:
            return FleetPaperResult(deliveries, (), "; ".join(report.reasons), report)

        if not proposed:
            return FleetPaperResult(deliveries, (), "NO_VALID_BOT_ALLOCATIONS", report)
        batch = []
        for allocation in proposed:
            qty = float(quantities[allocation.bot_id])
            stop = float(price) * (1 - stop_distance_pct / 100 if signal.direction.value == "LONG" else 1 + stop_distance_pct / 100)
            batch.append(dict(bot_id=allocation.bot_id, symbol=signal.symbol, timeframe=signal.timeframe,
                            direction=signal.direction.value, entry_price=float(price), quantity=qty,
                            signal_id=signal.signal_id, stop_price=stop))
        try:
            rows = self.ledger.open_positions_batch(batch, timestamp=signal.timestamp)
        except (ValueError, sqlite3.IntegrityError):
            # Batch transaction guarantees no partial fleet openings on conflict/failure.
            return FleetPaperResult(deliveries, (), "ATOMIC_BATCH_OPEN_FAILED", report)
        opened = tuple((row["bot_id"], signal.symbol, row["quantity"], row["entry_price"]) for row in rows)
        return FleetPaperResult(deliveries, opened, None, report)
