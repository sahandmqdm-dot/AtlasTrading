"""Regime-aware strategy evidence gate and timeframe-scaled horizon policies.

This module does not forecast target arrival time. It selects a research strategy only
when independent out-of-sample evidence clears conservative gates, and expresses
holding/expiry horizons in bars so they scale with the selected chart timeframe.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import re


@dataclass(frozen=True, slots=True)
class StrategyEvidence:
    strategy: str
    regime: str
    samples: int
    net_expectancy_r: float
    lower_confidence_bound_r: float
    max_drawdown_pct: float
    out_of_sample: bool
    costs_included: bool
    data_quality_passed: bool


@dataclass(frozen=True, slots=True)
class StrategySelection:
    status: str
    strategy: str | None
    regime: str
    eligible_count: int
    rejected: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class HorizonPolicy:
    strategy: str
    timeframe: str
    timeframe_seconds: int
    min_holding_bars: int
    max_holding_bars: int
    expiry_bars: int
    min_holding_seconds: int
    max_holding_seconds: int
    expiry_seconds: int
    eta_calibrated: bool
    status: str
    note: str


# Bars are operational research priors, not empirically calibrated forecasts.
# Expiry is deliberately wider than the expected holding window.
_PROFILES = {
    "MICRO_SCALPING": (1, 3, 5),
    "SCALPING": (2, 6, 8),
    "INTRADAY": (2, 8, 12),
    "MOMENTUM": (3, 12, 18),
    "SWING": (4, 24, 36),
    "POSITION": (12, 48, 72),
}

_COMPATIBLE_REGIMES = {
    "MICRO_SCALPING": {"TREND", "RANGE"},
    "SCALPING": {"TREND", "RANGE", "TRANSITION"},
    "INTRADAY": {"TREND", "RANGE", "TRANSITION"},
    "MOMENTUM": {"TREND", "VOLATILITY_EXPANSION"},
    "SWING": {"TREND", "TRANSITION"},
    "POSITION": {"TREND"},
}

_TIMEFRAME = re.compile(r"^(\d+)(s|m|h|d)$", re.IGNORECASE)


def _normalize_regime(regime: str) -> str:
    value = str(regime).strip().upper()
    aliases = {
        "STRONG_TREND": "TREND",
        "TRENDING": "TREND",
        "BREAKOUT": "TREND",
        "RANGING": "RANGE",
        "VOLATILE_RANGE": "VOLATILITY_EXPANSION",
    }
    return aliases.get(value, value)


def timeframe_to_seconds(timeframe: str) -> int:
    """Parse exchange-style timeframes such as 1m, 15m, 4h, 1d."""
    if not isinstance(timeframe, str):
        raise ValueError("timeframe must be a string")
    match = _TIMEFRAME.fullmatch(timeframe.strip())
    if not match:
        raise ValueError(f"Unsupported timeframe: {timeframe!r}")
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if amount <= 0:
        raise ValueError("timeframe must be positive")
    factor = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    seconds = amount * factor
    if seconds > 31_536_000:
        raise ValueError("timeframe is unreasonably large")
    return seconds


def select_strategy(
    candidates: list[StrategyEvidence],
    *,
    regime: str,
    data_quality_passed: bool,
    min_samples: int = 30,
    max_drawdown_pct: float = 20.0,
) -> StrategySelection:
    """Select the strategy with strongest positive OOS lower bound; otherwise WAIT.

    Costs must already be reflected in expectancy. A positive point estimate alone
    is insufficient: the lower confidence bound must also be strictly positive.
    """
    normalized_regime = _normalize_regime(regime)
    if not data_quality_passed:
        return StrategySelection("WAIT", None, normalized_regime, 0, (), "Data-quality gate failed")
    if normalized_regime not in {"TREND", "RANGE", "TRANSITION", "VOLATILITY_EXPANSION"}:
        return StrategySelection("WAIT", None, normalized_regime, 0, (), "Unknown or unsupported market regime")
    if isinstance(min_samples, bool) or min_samples < 1:
        raise ValueError("min_samples must be a positive integer")
    if not isfinite(float(max_drawdown_pct)) or max_drawdown_pct <= 0:
        raise ValueError("max_drawdown_pct must be finite and positive")

    eligible: list[StrategyEvidence] = []
    rejected: list[str] = []
    for item in candidates:
        name = str(item.strategy).strip().upper()
        item_regime = str(item.regime).strip().upper()
        reason = None
        numeric = (item.net_expectancy_r, item.lower_confidence_bound_r, item.max_drawdown_pct)
        if not all(isfinite(float(value)) for value in numeric):
            reason = "non-finite metrics"
        elif item_regime != normalized_regime:
            reason = "regime mismatch"
        elif name not in _COMPATIBLE_REGIMES or normalized_regime not in _COMPATIBLE_REGIMES[name]:
            reason = "strategy/regime incompatibility"
        elif not item.out_of_sample:
            reason = "not out-of-sample"
        elif not item.costs_included:
            reason = "transaction costs missing"
        elif not item.data_quality_passed:
            reason = "candidate data-quality failed"
        elif item.samples < min_samples:
            reason = "insufficient samples"
        elif item.net_expectancy_r <= 0 or item.lower_confidence_bound_r <= 0:
            reason = "no statistically conservative positive edge"
        elif item.max_drawdown_pct > max_drawdown_pct:
            reason = "drawdown limit exceeded"
        if reason:
            rejected.append(f"{name}: {reason}")
        else:
            eligible.append(item)

    if not eligible:
        return StrategySelection(
            "WAIT", None, normalized_regime, 0, tuple(rejected),
            "No strategy passed all out-of-sample, cost, sample, regime and drawdown gates",
        )
    eligible.sort(key=lambda row: (row.lower_confidence_bound_r, row.net_expectancy_r, -row.max_drawdown_pct), reverse=True)
    chosen = eligible[0]
    return StrategySelection(
        "RESEARCH_CANDIDATE", chosen.strategy, normalized_regime, len(eligible),
        tuple(rejected),
        "Highest positive OOS lower confidence bound; selection is research-only, not trade authorization",
    )


def build_horizon_policy(
    *,
    strategy: str,
    timeframe: str,
    regime: str,
    data_quality_passed: bool,
    volatility_ratio: float | None = None,
    volatility_state: str | None = None,
) -> HorizonPolicy:
    """Build a timeframe-scaled holding/expiry policy, not a target ETA forecast."""
    name = str(strategy).strip().upper()
    normalized_regime = _normalize_regime(regime)
    tf_seconds = timeframe_to_seconds(timeframe)
    if name not in _PROFILES:
        raise ValueError(f"Unsupported strategy: {strategy!r}")
    if volatility_ratio is not None and (not isfinite(float(volatility_ratio)) or volatility_ratio < 0):
        raise ValueError("volatility_ratio must be finite and non-negative")
    min_bars, max_bars, expiry_bars = _PROFILES[name]
    compatible = normalized_regime in _COMPATIBLE_REGIMES[name]
    if not data_quality_passed:
        status = "BLOCKED_DATA_QUALITY"
        note = "No strategy horizon may be acted on while required market data is invalid or stale."
    elif not compatible:
        status = "INCOMPATIBLE_REGIME"
        note = "Strategy is not eligible for this detected regime; use WAIT or another validated candidate."
    elif (
        str(volatility_state or "").strip().upper() in {"HIGH", "EXTREME"}
        or (normalized_regime == "VOLATILITY_EXPANSION" and volatility_ratio is not None and volatility_ratio >= 2.5)
    ):
        status = "REVIEW_REQUIRED"
        note = "High/extreme volatility: do not use the default horizon without a volatility-specific validation."
    else:
        status = "RESEARCH_POLICY"
        note = "Bar-scaled research prior only. ETA remains uncalibrated and must not be presented as a time prediction."
    return HorizonPolicy(
        strategy=name, timeframe=timeframe.strip(), timeframe_seconds=tf_seconds,
        min_holding_bars=min_bars, max_holding_bars=max_bars, expiry_bars=expiry_bars,
        min_holding_seconds=min_bars * tf_seconds,
        max_holding_seconds=max_bars * tf_seconds,
        expiry_seconds=expiry_bars * tf_seconds,
        eta_calibrated=False, status=status, note=note,
    )
