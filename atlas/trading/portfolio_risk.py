"""Wallet-independent portfolio concentration checks for paper research."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite, sqrt


@dataclass(frozen=True, slots=True)
class PaperExposure:
    symbol: str
    direction: str
    quote_notional: float


@dataclass(frozen=True, slots=True)
class PortfolioRiskReport:
    allowed: bool
    gross_notional: float
    net_directional_notional: float
    position_count: int
    max_pairwise_abs_correlation: float | None
    weighted_correlation_risk: float | None
    reasons: tuple[str, ...]
    long_notional: float = 0.0
    short_notional: float = 0.0
    largest_position_share: float = 0.0
    largest_position_symbol: str | None = None
    risk_level: str = "NORMAL"


def _correlation(a: Sequence[float], b: Sequence[float]) -> float | None:
    if (
        not isinstance(a, Sequence)
        or not isinstance(b, Sequence)
        or isinstance(a, (str, bytes))
        or isinstance(b, (str, bytes))
        or len(a) != len(b)
        or len(a) < 3
    ):
        return None
    try:
        left = [float(x) for x in a]
        right = [float(x) for x in b]
    except (TypeError, ValueError, OverflowError):
        return None
    if any(not isfinite(x) for x in (*left, *right)):
        return None
    ma, mb = sum(left) / len(left), sum(right) / len(right)
    da, db = [x - ma for x in left], [x - mb for x in right]
    va, vb = sum(x * x for x in da), sum(x * x for x in db)
    if va <= 0 or vb <= 0:
        return None
    covariance = sum(x * y for x, y in zip(da, db, strict=True))
    return max(-1.0, min(1.0, covariance / sqrt(va * vb)))


def assess_paper_portfolio(
    positions: Sequence[PaperExposure],
    returns_by_symbol: Mapping[str, Sequence[float]],
    *,
    max_positions: int = 5,
    max_gross_notional: float = 500.0,
    max_directional_notional: float = 300.0,
    max_weighted_correlation: float = 0.85,
) -> PortfolioRiskReport:
    """Assess fixed-quote paper exposure; deliberately accepts no wallet/equity input."""
    if isinstance(max_positions, bool) or not isinstance(max_positions, int) or max_positions < 1:
        raise ValueError("max_positions must be a positive integer")
    limit_values = (max_gross_notional, max_directional_notional, max_weighted_correlation)
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float)) for value in limit_values
    ):
        raise ValueError("Portfolio limits must be numeric")
    try:
        gross_limit, directional_limit, correlation_limit = map(float, limit_values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Portfolio limits must be numeric") from exc
    if (
        not all(isfinite(x) for x in (gross_limit, directional_limit, correlation_limit))
        or gross_limit <= 0
        or directional_limit <= 0
    ):
        raise ValueError("Portfolio limits must be finite and positive")
    if not 0 < correlation_limit <= 1:
        raise ValueError("Correlation limit must be in (0, 1]")

    if not isinstance(returns_by_symbol, Mapping):
        raise ValueError("returns_by_symbol must be a mapping")
    normalized_returns: dict[str, Sequence[float]] = {}
    for key, values in returns_by_symbol.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Return-series symbols must be non-empty strings")
        normalized_key = key.strip().upper()
        if normalized_key in normalized_returns:
            raise ValueError("Return-series symbols collide after normalization")
        normalized_returns[normalized_key] = values
    seen: set[str] = set()
    signed: list[float] = []
    gross = 0.0
    long_gross = short_gross = 0.0
    reasons: list[str] = []
    normalized_positions: list[tuple[PaperExposure, str, float]] = []

    for pos in positions:
        if not isinstance(pos.symbol, str) or not isinstance(pos.direction, str):
            raise ValueError("Portfolio symbol and direction must be strings")
        symbol = pos.symbol.strip().upper()
        direction = pos.direction.strip().upper()
        if not symbol or symbol in seen:
            raise ValueError("Portfolio symbols must be non-empty and unique")
        if direction not in {"LONG", "SHORT"}:
            raise ValueError("Position direction must be LONG or SHORT")
        if (
            isinstance(pos.quote_notional, bool)
            or not isinstance(pos.quote_notional, (int, float))
            or not isfinite(float(pos.quote_notional))
            or float(pos.quote_notional) <= 0
        ):
            raise ValueError("Position notional must be finite and positive")
        notional = float(pos.quote_notional)
        seen.add(symbol)
        gross += notional
        signed.append(notional if direction == "LONG" else -notional)
        if direction == "LONG":
            long_gross += notional
        else:
            short_gross += notional
        normalized_positions.append((pos, symbol, notional))

    net = sum(signed)
    largest_symbol = max(normalized_positions, key=lambda item: item[2])[1] if normalized_positions else None
    largest_share = (max((item[2] for item in normalized_positions), default=0.0) / gross) if gross else 0.0
    if len(positions) > max_positions:
        reasons.append("paper position-count limit exceeded")
    if gross > gross_limit:
        reasons.append("paper gross-notional limit exceeded")
    if abs(net) > directional_limit:
        reasons.append("paper net-directional-notional limit exceeded")

    weighted_sum = weight_total = 0.0
    max_corr: float | None = None
    missing_pairs = 0
    for i, (left, left_symbol, left_notional) in enumerate(normalized_positions):
        for right, right_symbol, right_notional in normalized_positions[i + 1 :]:
            corr = _correlation(
                normalized_returns.get(left_symbol, ()),
                normalized_returns.get(right_symbol, ()),
            )
            if corr is None:
                missing_pairs += 1
                continue
            magnitude = abs(corr)
            max_corr = magnitude if max_corr is None else max(max_corr, magnitude)
            # Correlation increases portfolio risk when the positions' signed
            # exposures move together; a genuine hedge is not treated as crowding.
            left_sign = 1.0 if left.direction.strip().upper() == "LONG" else -1.0
            right_sign = 1.0 if right.direction.strip().upper() == "LONG" else -1.0
            aligned_corr = max(0.0, corr * left_sign * right_sign)
            weight = left_notional * right_notional
            weighted_sum += aligned_corr * weight
            weight_total += weight

    if missing_pairs:
        weighted_corr = None
        reasons.append(
            f"portfolio correlation evidence incomplete ({missing_pairs} pair(s) missing)"
        )
    else:
        weighted_corr = weighted_sum / weight_total if weight_total else 0.0
        if weighted_corr > correlation_limit:
            reasons.append("paper correlation/concentration limit exceeded")

    risk_level = "CRITICAL" if reasons else "NORMAL"
    if not reasons and (
        (gross_limit > 0 and gross >= gross_limit * 0.8)
        or (directional_limit > 0 and abs(net) >= directional_limit * 0.8)
        or largest_share >= 0.75
    ):
        risk_level = "WARNING"
    return PortfolioRiskReport(
        not reasons, gross, net, len(positions), max_corr, weighted_corr, tuple(reasons),
        long_gross, short_gross, largest_share, largest_symbol, risk_level,
    )
