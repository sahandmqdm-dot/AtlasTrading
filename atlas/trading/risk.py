"""Independent price-based risk controls; never reads wallet/account equity."""

from dataclasses import dataclass
from math import isfinite

from atlas.trading.models import Direction, RiskParameters


@dataclass(frozen=True, slots=True)
class PositionRisk:
    quote_notional: float
    quantity: float
    stop_distance: float
    risk_quote: float
    risk_pct_of_notional: float
    estimated_liquidation_price: float
    liquidation_distance_pct: float
    maintenance_margin_rate: float
    risk_tier: int | None = None
    risk_tier_source: str = "configured_fallback"


def _positive_finite(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(float(value))
        and float(value) > 0
    )


def build_bracket(
    direction: Direction, entry: float, atr: float, parameters: RiskParameters
) -> tuple[float, float]:
    parameters.validate()
    if not isinstance(direction, Direction):
        raise ValueError("Direction must be LONG or SHORT")
    if not _positive_finite(entry) or not _positive_finite(atr):
        raise ValueError("Entry and ATR must be finite and positive")
    entry, atr = float(entry), float(atr)
    distance = atr * parameters.atr_multiple_stop
    target_distance = distance * parameters.reward_risk_ratio
    if not isfinite(distance) or not isfinite(target_distance) or distance >= entry:
        raise ValueError("ATR stop distance must be finite and below entry")
    if direction == Direction.SHORT and target_distance >= entry:
        raise ValueError("SHORT take-profit must remain above zero")
    return (
        (entry - distance, entry + target_distance)
        if direction == Direction.LONG
        else (entry + distance, entry - target_distance)
    )


def quantity_for_fixed_notional(price: float, parameters: RiskParameters) -> float:
    """Fixed quote exposure, not a fraction of wallet balance or account equity."""
    parameters.validate()
    if not _positive_finite(price):
        raise ValueError("Price must be finite and positive")
    price = float(price)
    return parameters.fixed_quote_notional / price


def estimate_liquidation_price(
    direction: Direction,
    entry: float,
    *,
    leverage: float = 1.0,
    maintenance_margin_rate: float,
) -> float:
    """Approximate isolated linear-contract liquidation; not an exchange risk-tier quote."""
    if not isinstance(direction, Direction):
        raise ValueError("Direction must be LONG or SHORT")
    if not _positive_finite(entry):
        raise ValueError("Entry price must be finite and positive")
    if (
        isinstance(leverage, bool)
        or not isinstance(leverage, (int, float))
        or not isfinite(float(leverage))
        or not 1 <= float(leverage) <= 100
    ):
        raise ValueError("Leverage must be finite and between 1x and 100x")
    if (
        isinstance(maintenance_margin_rate, bool)
        or not isinstance(maintenance_margin_rate, (int, float))
        or not isfinite(float(maintenance_margin_rate))
        or not 0 <= float(maintenance_margin_rate) < 1.0
    ):
        raise ValueError("Maintenance margin rate must be finite and in [0, 1)")
    entry, leverage, maintenance_margin_rate = (
        float(entry),
        float(leverage),
        float(maintenance_margin_rate),
    )
    liquidation = (
        entry * (1 - 1 / leverage) / (1 - maintenance_margin_rate)
        if direction == Direction.LONG
        else entry * (1 + 1 / leverage) / (1 + maintenance_margin_rate)
    )
    if not isfinite(liquidation):
        raise ValueError("Liquidation-price calculation overflowed")
    return liquidation


def calculate_position_risk(
    direction: Direction,
    entry: float,
    stop_loss: float,
    parameters: RiskParameters,
    *,
    leverage: float = 1.0,
    maintenance_margin_rate: float = 0.005,
    exchange_tiers: list[dict] | None = None,
    contract_value: float | None = None,
) -> PositionRisk:
    if not isinstance(direction, Direction):
        raise ValueError("Direction must be LONG or SHORT")
    if not _positive_finite(entry) or not _positive_finite(stop_loss):
        raise ValueError("Entry and stop-loss must be finite and positive")
    entry, stop_loss = float(entry), float(stop_loss)
    parameters.validate()
    if direction == Direction.LONG and stop_loss >= entry:
        raise ValueError("LONG stop-loss must be below entry")
    if direction == Direction.SHORT and stop_loss <= entry:
        raise ValueError("SHORT stop-loss must be above entry")
    quantity = quantity_for_fixed_notional(entry, parameters)
    notional = quantity * entry
    distance = abs(entry - stop_loss)
    selected_tier = None
    tier_source = "configured_fallback"
    if exchange_tiers is not None:
        if not _positive_finite(contract_value):
            raise ValueError("A valid exchange contract_value is required with exchange_tiers")
        if not isinstance(exchange_tiers, list) or not exchange_tiers:
            raise ValueError("Exchange risk tiers must be a non-empty list")
        contract_value = float(contract_value)
        contract_count = quantity / contract_value
        matching = []
        for tier in exchange_tiers:
            if not isinstance(tier, dict):
                raise ValueError("Exchange risk tier must be an object")
            try:
                minimum, maximum = float(tier["min_size"]), float(tier["max_size"])
                maintenance = float(tier["maintenance_margin_rate"])
                tier_number = int(tier["tier"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Exchange risk tier fields are invalid") from exc
            if (
                not all(isfinite(value) for value in (minimum, maximum, maintenance))
                or minimum < 0
                or maximum <= minimum
                or not 0 < maintenance < 1.0
                or tier_number < 1
            ):
                raise ValueError("Exchange risk tier values are invalid")
            if minimum <= contract_count <= maximum:
                matching.append(tier)
        if not matching:
            raise ValueError("Position size is outside the fetched exchange risk tiers")
        selected_tier = min(matching, key=lambda tier: int(tier["tier"]))
        maintenance_margin_rate = float(selected_tier["maintenance_margin_rate"])
        tier_source = str(selected_tier.get("source", "exchange"))
    liquidation = estimate_liquidation_price(
        direction,
        entry,
        leverage=leverage,
        maintenance_margin_rate=maintenance_margin_rate,
    )
    return PositionRisk(
        notional,
        quantity,
        distance,
        distance * quantity,
        distance / entry * 100,
        liquidation,
        abs(entry - liquidation) / entry * 100,
        maintenance_margin_rate,
        int(selected_tier["tier"]) if selected_tier else None,
        tier_source,
    )


def risk_gate(*, atr_pct: float, data_valid: bool, parameters: RiskParameters):
    parameters.validate()
    if not data_valid:
        return False, "market data quality gate failed"
    if (
        isinstance(atr_pct, bool)
        or not isinstance(atr_pct, (int, float))
        or not isfinite(float(atr_pct))
        or atr_pct < 0
    ):
        return False, "ATR volatility data invalid"
    if atr_pct > parameters.max_atr_pct:
        return False, "volatility exceeds configured maximum"
    return True, "price-based risk checks passed"
