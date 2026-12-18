"""Independent futures scenario plans and non-authorizing setup diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from statistics import fmean

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction, RiskParameters


@dataclass(frozen=True, slots=True)
class ScenarioPlan:
    side: Direction
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    atr: float
    stop_distance: float
    stop_distance_pct: float
    reward_risk: float
    notional: float
    quantity: float
    risk_quote: float
    status: str
    setup_name: str
    conditions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FuturesScenarioPlans:
    long: ScenarioPlan
    short: ScenarioPlan
    setup_status: str
    setup_name: str
    candidate: Direction | None
    diagnostics: tuple[str, ...]


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1 - alpha) * result
    return result


def _atr(rows: list[OHLCV], period: int = 14) -> float:
    trs = []
    for idx in range(1, len(rows)):
        candle, previous = rows[idx], rows[idx - 1]
        trs.append(
            max(
                float(candle.high - candle.low),
                abs(float(candle.high - previous.close)),
                abs(float(candle.low - previous.close)),
            )
        )
    return fmean(trs[-period:])


def build_futures_scenarios(
    candles: list[OHLCV],
    *,
    data_valid: bool = True,
    parameters: RiskParameters | None = None,
) -> FuturesScenarioPlans:
    """Calculate both directional ATR brackets without treating either as an entry signal."""
    params = parameters or RiskParameters()
    params.validate()
    if not data_valid:
        raise ValueError("Scenario calculations blocked by data-quality gate")
    if len(candles) < 60:
        raise ValueError("At least 60 candles required for scenario plans")
    rows = sorted(candles, key=lambda candle: candle.timestamp)
    closes = [float(row.close) for row in rows]
    opens = [float(row.open) for row in rows]
    highs = [float(row.high) for row in rows]
    lows = [float(row.low) for row in rows]
    volumes = [float(row.volume) for row in rows]
    if any(
        not all(isfinite(value) and value > 0 for value in values)
        for values in (closes, opens, highs, lows)
    ):
        raise ValueError("Invalid or non-positive OHLC values")
    if any(not isfinite(volume) or volume < 0 for volume in volumes):
        raise ValueError("Invalid volume values")
    if any(
        low > min(open_, close) or high < max(open_, close) or low > high
        for open_, high, low, close in zip(opens, highs, lows, closes, strict=True)
    ):
        raise ValueError("OHLC integrity validation failed")

    entry = closes[-1]
    atr = _atr(rows)
    atr_pct = atr / entry * 100
    if not isfinite(atr) or atr <= 0 or atr_pct > params.max_atr_pct:
        raise ValueError("ATR volatility outside configured risk gate")
    stop_distance = atr * params.atr_multiple_stop
    if stop_distance >= entry:
        raise ValueError("ATR stop distance invalid relative to price")

    ema9, ema21, ema55 = (
        _ema(closes[-min(len(closes), period * 3) :], period) for period in (9, 21, 55)
    )
    momentum5 = closes[-1] / closes[-6] - 1 if len(closes) >= 6 else 0
    volume_mean = fmean(volumes[-21:-1]) if len(volumes) >= 21 else 0
    volume_ratio = volumes[-1] / volume_mean if volume_mean > 0 else 0
    previous_high = max(highs[-21:-1])
    previous_low = min(lows[-21:-1])
    setup = "No confirmed setup"
    candidate = None
    status = "NO_SETUP"
    diagnostics = ["Both sides are scenario calculations, not trade authorization."]

    if ema9 > ema21 > ema55 and entry > ema9 and momentum5 > 0 and volume_ratio >= 1.0:
        setup, candidate, status = "Trend continuation LONG", Direction.LONG, "READY"
    elif ema9 < ema21 < ema55 and entry < ema9 and momentum5 < 0 and volume_ratio >= 1.0:
        setup, candidate, status = "Trend continuation SHORT", Direction.SHORT, "READY"
    elif entry > previous_high and volume_ratio >= 1.3:
        setup, candidate, status = "20-candle breakout LONG", Direction.LONG, "READY"
    elif entry < previous_low and volume_ratio >= 1.3:
        setup, candidate, status = "20-candle breakdown SHORT", Direction.SHORT, "READY"
    else:
        diagnostics.append(
            f"No confirmed trigger: EMA9/21/55={ema9:.6g}/{ema21:.6g}/{ema55:.6g}, "
            f"5-candle momentum={momentum5:+.2%}, volume ratio={volume_ratio:.2f}x."
        )

    def plan(side: Direction) -> ScenarioPlan:
        if side == Direction.LONG:
            stop = entry - stop_distance
            tp1 = entry + stop_distance
            tp2 = entry + stop_distance * params.reward_risk_ratio
        else:
            stop = entry + stop_distance
            tp1 = entry - stop_distance
            tp2 = entry - stop_distance * params.reward_risk_ratio
        quantity = params.fixed_quote_notional / entry
        risk_quote = params.fixed_quote_notional * stop_distance / entry
        side_status = (
            status
            if candidate == side
            else ("SCENARIO_ONLY" if status != "READY" else "OPPOSITE_SCENARIO")
        )
        side_setup = setup if candidate == side else "Counter-direction scenario"
        return ScenarioPlan(
            side=side,
            entry=entry,
            stop_loss=stop,
            take_profit_1=tp1,
            take_profit_2=tp2,
            atr=atr,
            stop_distance=stop_distance,
            stop_distance_pct=stop_distance / entry * 100,
            reward_risk=params.reward_risk_ratio,
            notional=params.fixed_quote_notional,
            quantity=quantity,
            risk_quote=risk_quote,
            status=side_status,
            setup_name=side_setup,
            conditions=(
                "ATR-based bracket",
                "Fixed quote notional; wallet balance excluded",
                "1x paper leverage",
                "No order is generated",
            ),
        )

    return FuturesScenarioPlans(
        plan(Direction.LONG), plan(Direction.SHORT), status, setup, candidate, tuple(diagnostics)
    )
