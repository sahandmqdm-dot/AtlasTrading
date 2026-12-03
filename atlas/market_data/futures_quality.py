"""Fail-closed quality checks for Futures reference prices."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from math import isfinite


@dataclass(frozen=True, slots=True)
class PriceQualityReport:
    valid: bool
    errors: tuple[str, ...]
    age_seconds: float | None = None


def validate_mark_price(
    *,
    mark_price: Decimal | None,
    source_timestamp: datetime | None,
    received_timestamp: datetime | None,
    symbol: str,
    expected_symbol: str,
    now: datetime | None = None,
    max_age_seconds: float = 5.0,
    max_future_skew_seconds: float = 2.0,
) -> PriceQualityReport:
    """Validate a Futures mark price before risk sizing; never silently substitute last price."""
    errors: list[str] = []
    clock = now or datetime.now(timezone.utc)
    timestamps = (("now", clock), ("source_timestamp", source_timestamp),
                  ("received_timestamp", received_timestamp))
    for name, value in timestamps:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            errors.append(f"{name} must be timezone-aware")
    if errors:
        return PriceQualityReport(False, tuple(errors))
    if not isinstance(mark_price, Decimal) or not mark_price.is_finite() or mark_price <= 0:
        errors.append("mark_price must be a finite positive Decimal")
    if not isinstance(symbol, str) or not symbol.strip() or symbol != expected_symbol:
        errors.append("mark price symbol mismatch")
    if (not isfinite(max_age_seconds) or not isfinite(max_future_skew_seconds)
            or max_age_seconds < 0 or max_future_skew_seconds < 0):
        errors.append("age and future-skew limits must be finite and nonnegative")
    source_utc = source_timestamp.astimezone(timezone.utc)
    received_utc = received_timestamp.astimezone(timezone.utc)
    now_utc = clock.astimezone(timezone.utc)
    age = (now_utc - source_utc).total_seconds()
    receive_age = (now_utc - received_utc).total_seconds()
    if age < -max_future_skew_seconds:
        errors.append("mark price source timestamp is in the future")
    if age > max_age_seconds:
        errors.append("mark price is stale")
    if receive_age < -max_future_skew_seconds:
        errors.append("received timestamp is in the future")
    if received_utc < source_utc:
        errors.append("received timestamp precedes source timestamp")
    return PriceQualityReport(not errors, tuple(errors), age)

@dataclass(frozen=True, slots=True)
class FuturesDataQualityReport:
    """Layered gate: core data, derivatives, strategy inputs, and risk inputs."""

    core_valid: bool
    derivatives_valid: bool
    strategy_valid: bool
    risk_valid: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def can_analyze(self) -> bool:
        return self.core_valid and self.derivatives_valid and self.strategy_valid

    @property
    def can_size_risk(self) -> bool:
        return self.can_analyze and self.risk_valid


def evaluate_futures_data_quality(
    *,
    core_valid: bool,
    market_context: dict[str, object],
    required_derivatives_fields: tuple[str, ...] = (),
    required_strategy_fields: tuple[str, ...] = (),
    mark_price: Decimal | None,
    mark_source_timestamp: datetime | None,
    mark_received_timestamp: datetime | None,
    symbol: str,
    expected_symbol: str,
    now: datetime | None = None,
    max_mark_age_seconds: float = 5.0,
) -> FuturesDataQualityReport:
    """Evaluate the four independent gates without treating missing optional data as zero."""
    errors: list[str] = []
    warnings: list[str] = []
    derivatives_errors: list[str] = []
    strategy_errors: list[str] = []

    if core_valid is not True:
        errors.append("core market data integrity gate failed")

    for field in required_derivatives_fields:
        value = market_context.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            derivatives_errors.append(f"required derivatives field missing or non-numeric: {field}")
        else:
            try:
                if not Decimal(str(value)).is_finite():
                    derivatives_errors.append(f"required derivatives field is non-finite: {field}")
            except Exception:
                derivatives_errors.append(f"required derivatives field is invalid: {field}")

    for field in required_strategy_fields:
        if field not in market_context or market_context[field] is None:
            strategy_errors.append(f"required strategy input missing: {field}")
        else:
            value = market_context[field]
            if isinstance(value, bool):
                strategy_errors.append(f"required strategy input is invalid: {field}")
            elif isinstance(value, (int, float, Decimal)):
                try:
                    if not Decimal(str(value)).is_finite():
                        strategy_errors.append(f"required strategy input is non-finite: {field}")
                except Exception:
                    strategy_errors.append(f"required strategy input is invalid: {field}")

    mark_report = validate_mark_price(
        mark_price=mark_price,
        source_timestamp=mark_source_timestamp,
        received_timestamp=mark_received_timestamp,
        symbol=symbol,
        expected_symbol=expected_symbol,
        now=now,
        max_age_seconds=max_mark_age_seconds,
    )
    errors.extend(derivatives_errors)
    errors.extend(strategy_errors)
    errors.extend(mark_report.errors)
    if not mark_report.valid:
        warnings.append("risk sizing is blocked until a valid Mark Price is available")

    return FuturesDataQualityReport(
        core_valid=core_valid is True,
        derivatives_valid=not derivatives_errors,
        strategy_valid=not strategy_errors,
        risk_valid=mark_report.valid,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )

