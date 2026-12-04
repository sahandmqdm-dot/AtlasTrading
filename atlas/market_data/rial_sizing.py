"""Conservative read-only sizing math for Nobitex rial-quoted spot markets."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True, slots=True)
class RialSpotEstimate:
    budget_toman: Decimal
    budget_rial: Decimal
    ask_rial_per_unit: Decimal
    quantity: Decimal
    estimated_cost_rial: Decimal
    remaining_rial: Decimal


def estimate_rial_spot_buy(
    budget_toman: Decimal | int | float | str,
    best_ask_rial: Decimal | int | float | str,
) -> RialSpotEstimate:
    """Estimate gross base quantity from a toman budget and direct RLS best ask.

    Fees, lot-size constraints, slippage beyond the top ask, and partial fills are
    intentionally excluded and must be applied before any real order decision.
    """
    try:
        budget = Decimal(str(budget_toman))
        ask = Decimal(str(best_ask_rial))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("budget and ask price must be valid decimals") from exc
    if not budget.is_finite() or budget <= 0:
        raise ValueError("budget_toman must be finite and positive")
    if not ask.is_finite() or ask <= 0:
        raise ValueError("best_ask_rial must be finite and positive")
    budget_rial = budget * Decimal(10)
    quantity = budget_rial / ask
    cost = quantity * ask
    return RialSpotEstimate(
        budget_toman=budget,
        budget_rial=budget_rial,
        ask_rial_per_unit=ask,
        quantity=quantity,
        estimated_cost_rial=cost,
        remaining_rial=budget_rial - cost,
    )
