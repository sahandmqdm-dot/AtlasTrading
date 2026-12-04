"""Scenario Optimization Engine v1: deterministic, non-authorizing scenario benchmark.

All price levels are research inputs or candle-derived values. This module never
fetches data, authorizes entries, or submits orders.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from math import isfinite
from statistics import fmean

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction
from atlas.trading.position_sizing import calculate_futures_position_size


@dataclass(frozen=True, slots=True)
class DraftScenario:
    symbol: str
    timeframe: str
    direction: Direction
    entry: float
    stop_loss: float
    take_profit_2: float


@dataclass(frozen=True, slots=True)
class ScenarioOptimizationConfig:
    account_equity: float = 10_000.0
    risk_pct: float = 0.5
    fee_rate_per_side: float = 0.0005
    slippage_rate_per_side: float = 0.0005
    swing_lookback: int = 20
    atr_period: int = 14
    stop_atr_buffer: float = 0.25
    max_candle_gap_multiple: float = 1.5

    def validate(self) -> None:
        values = (
            self.account_equity,
            self.risk_pct,
            self.fee_rate_per_side,
            self.slippage_rate_per_side,
            self.stop_atr_buffer,
            self.max_candle_gap_multiple,
        )
        if any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(float(v))
            for v in values
        ):
            raise ValueError("Optimization configuration must be finite numeric values")
        if self.account_equity <= 0 or not 0 < self.risk_pct <= 5:
            raise ValueError("Invalid equity or risk budget")
        if not 0 <= self.fee_rate_per_side < 0.1:
            raise ValueError("Invalid fee rate")
        if not 0 <= self.slippage_rate_per_side < 0.1:
            raise ValueError("Invalid slippage rate")
        if self.stop_atr_buffer < 0 or self.swing_lookback < 5 or self.atr_period < 2:
            raise ValueError("Invalid ATR/swing configuration")
        if self.max_candle_gap_multiple < 1:
            raise ValueError("Invalid data freshness configuration")


@dataclass(frozen=True, slots=True)
class OptimizedScenario:
    name: str
    entry: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    risk_per_unit: float
    rr_tp1: float
    rr_tp2: float
    rr_tp3: float
    weighted_rr: float
    quantity: float
    notional: float
    estimated_loss_quote: float
    estimated_cost_quote: float
    status: str
    conditions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ScenarioOptimizationReport:
    symbol: str
    timeframe: str
    direction: Direction
    data_status: str
    atr: float | None
    atr_pct: float | None
    swing_high: float | None
    swing_low: float | None
    resistance_high: float | None
    support_levels: tuple[float, ...]
    invalidation: str
    scenarios: tuple[OptimizedScenario, ...]
    blockers: tuple[str, ...]
    authorization: str = "WAIT"


def _atr(rows: list[OHLCV], period: int) -> float:
    true_ranges = []
    for index in range(1, len(rows)):
        current, previous = rows[index], rows[index - 1]
        high, low, previous_close = float(current.high), float(current.low), float(previous.close)
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    return fmean(true_ranges[-period:])


def _validate_candles(
    rows: list[OHLCV], draft: DraftScenario, config: ScenarioOptimizationConfig
) -> list[OHLCV]:
    if len(rows) < max(60, config.swing_lookback + config.atr_period + 2):
        raise ValueError("Insufficient history for ATR and structural benchmark")
    ordered = sorted(rows, key=lambda row: row.timestamp)
    if any(row.symbol != draft.symbol or row.timeframe != draft.timeframe for row in ordered):
        raise ValueError("Candle symbol/timeframe mismatch")
    if draft.timeframe != "1h":
        raise ValueError("Scenario benchmark v1 requires 1h candles")
    if any(row.source.strip() == "" for row in ordered):
        raise ValueError("Missing candle source provenance")
    if len({row.timestamp for row in ordered}) != len(ordered):
        raise ValueError("Duplicate candle timestamps")
    interval = timedelta(hours=1)
    for previous, current in zip(ordered, ordered[1:], strict=False):
        gap = (current.timestamp - previous.timestamp).total_seconds()
        if gap <= 0 or gap > interval.total_seconds() * config.max_candle_gap_multiple:
            raise ValueError("Candle gap or ordering violates data-quality gate")
    for row in ordered:
        o, h, low, c, volume = map(float, (row.open, row.high, row.low, row.close, row.volume))
        if (
            not all(isfinite(v) and v > 0 for v in (o, h, low, c))
            or not isfinite(volume)
            or volume < 0
            or low > min(o, c)
            or h < max(o, c)
            or low > h
        ):
            raise ValueError("Invalid OHLCV candle")
    if ordered[-1].timestamp.tzinfo is None:
        raise ValueError("Candle timestamps must be timezone-aware")
    return ordered


def optimize_short_scenarios(
    draft: DraftScenario,
    candles: list[OHLCV],
    *,
    resistance_zone: tuple[float, float],
    support_levels: tuple[float, float, float],
    data_valid: bool,
    config: ScenarioOptimizationConfig | None = None,
) -> ScenarioOptimizationReport:
    """Build three SHORT plans; caller must enforce live timestamp/freshness gates."""
    cfg = config or ScenarioOptimizationConfig()
    cfg.validate()
    if not data_valid:
        raise ValueError("Optimization blocked by market data quality gate")
    if draft.direction != Direction.SHORT:
        raise ValueError("Benchmark v1 is scoped to SHORT scenarios")
    numeric = (draft.entry, draft.stop_loss, draft.take_profit_2, *resistance_zone, *support_levels)
    if any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not isfinite(float(v))
        or float(v) <= 0
        for v in numeric
    ):
        raise ValueError("All scenario prices must be finite and positive")
    resistance_low, resistance_high = resistance_zone
    if resistance_low > resistance_high:
        raise ValueError("Resistance zone is inverted")
    supports = tuple(float(level) for level in support_levels)
    if len(set(supports)) != 3 or not (supports[0] > supports[1] > supports[2]):
        raise ValueError("Three distinct descending support levels are required")

    rows = _validate_candles(candles, draft, cfg)
    atr = _atr(rows, cfg.atr_period)
    last_close = float(rows[-1].close)
    if not isfinite(atr) or atr <= 0:
        raise ValueError("ATR is invalid")
    atr_pct = atr / last_close * 100
    prior = rows[-(cfg.swing_lookback + 1) : -1]
    swing_high = max(float(row.high) for row in prior)
    swing_low = min(float(row.low) for row in prior)
    structural_ceiling = max(swing_high, resistance_high)
    stop = structural_ceiling + cfg.stop_atr_buffer * atr
    blockers = []
    if draft.stop_loss <= draft.entry:
        blockers.append("Draft SHORT stop is not above entry")
    if draft.take_profit_2 >= draft.entry:
        blockers.append("Draft TP2 is not below entry")
    if last_close > resistance_high:
        blockers.append("Last close is above supplied resistance zone")
    if atr_pct > 8:
        blockers.append("Extreme ATR regime: scenario sizing requires manual review")

    entries = (
        (
            "AGGRESSIVE",
            draft.entry,
            supports,
            ("Requires bearish 1H trigger; no blind market entry.",),
        ),
        (
            "PULLBACK",
            (resistance_low + resistance_high) / 2,
            supports,
            ("Limit zone is conditional on rejection confirmation.",),
        ),
        (
            "BREAKDOWN",
            supports[0] - 0.1 * atr,
            (supports[1], supports[2], supports[2] - 1.5 * atr),
            ("Requires 1H close below first support and failed retest.",),
        ),
    )
    plans = []
    for name, entry, targets, conditions in entries:
        tp1, tp2, tp3 = targets
        if entry <= 0 or stop <= entry:
            blockers.append(f"{name}: invalid short bracket")
            continue
        if not tp3 < tp2 < tp1 < entry:
            blockers.append(f"{name}: supports are not below entry in descending target order")
            continue
        risk = stop - entry
        rr1, rr2, rr3 = tuple((entry - target) / risk for target in (tp1, tp2, tp3))
        weighted_rr = 0.25 * rr1 + 0.35 * rr2 + 0.40 * rr3
        try:
            sizing = calculate_futures_position_size(
                Direction.SHORT,
                entry,
                stop,
                account_equity=cfg.account_equity,
                risk_pct=cfg.risk_pct,
                max_leverage=1.0,
                fee_rate_per_side=cfg.fee_rate_per_side,
                slippage_rate_per_side=cfg.slippage_rate_per_side,
            )
        except ValueError as exc:
            blockers.append(f"{name}: sizing rejected ({exc})")
            continue
        plans.append(
            OptimizedScenario(
                name=name,
                entry=entry,
                stop_loss=stop,
                tp1=tp1,
                tp2=tp2,
                tp3=tp3,
                risk_per_unit=risk,
                rr_tp1=rr1,
                rr_tp2=rr2,
                rr_tp3=rr3,
                weighted_rr=weighted_rr,
                quantity=sizing.quantity,
                notional=sizing.quote_notional,
                estimated_loss_quote=sizing.estimated_loss_at_stop_quote,
                estimated_cost_quote=sizing.estimated_round_trip_cost_quote,
                status="CONDITIONAL" if not blockers else "REVIEW_REQUIRED",
                conditions=conditions
                + (
                    "Stop = max(prior swing high, resistance high) + ATR buffer.",
                    "R:R excludes probability of fill and gap risk.",
                    "Position size includes estimated round-trip fees and slippage.",
                ),
            )
        )

    return ScenarioOptimizationReport(
        symbol=draft.symbol,
        timeframe=draft.timeframe,
        direction=draft.direction,
        data_status="PASS",
        atr=atr,
        atr_pct=atr_pct,
        swing_high=swing_high,
        swing_low=swing_low,
        resistance_high=resistance_high,
        support_levels=supports,
        invalidation=(
            f"SHORT thesis invalidated by confirmed 1H acceptance above "
            f"{resistance_high:.8g} followed by successful retest as support."
        ),
        scenarios=tuple(plans),
        blockers=tuple(blockers),
    )
