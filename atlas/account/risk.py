"""Fail-closed account-risk diagnostics using exchange-reported liquidation data.

This module does not estimate liquidation prices, certify exchange margin tiers,
or authorize order submission. Missing source values remain a hard block.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class AccountRiskInput:
    account_snapshot_id: str
    market_snapshot_id: str
    source: str
    account_payload_sha256: str
    as_of: datetime
    margin_mode: str
    position_side: str
    account_equity: Decimal
    available_margin: Decimal
    initial_margin: Decimal
    maintenance_margin: Decimal
    fee_reserve: Decimal
    mark_price: Decimal
    liquidation_price: Decimal
    max_age_seconds: int = 30


@dataclass(frozen=True, slots=True)
class AccountRiskAssessment:
    valid: bool
    status: str
    liquidation_distance_bps: Decimal | None
    equity_buffer: Decimal | None
    risk_gate_passed: bool
    reasons: tuple[str, ...]


def _valid_decimal(value: Any, *, positive: bool = False) -> bool:
    return (
        isinstance(value, Decimal) and value.is_finite() and (value > 0 if positive else value >= 0)
    )


def assess_account_risk(
    data: AccountRiskInput, *, reference_time: datetime
) -> AccountRiskAssessment:
    """Classify account risk from a single causally valid source snapshot."""
    reasons: list[str] = []
    if not isinstance(data, AccountRiskInput):
        return AccountRiskAssessment(False, "UNKNOWN", None, None, False, ("INPUT_TYPE_INVALID",))
    for name, value in (
        ("account_snapshot_id", data.account_snapshot_id),
        ("market_snapshot_id", data.market_snapshot_id),
        ("source", data.source),
    ):
        if not isinstance(value, str) or not value.strip():
            reasons.append(f"{name.upper()}_MISSING")
    if (
        not isinstance(data.account_payload_sha256, str)
        or len(data.account_payload_sha256) != 64
        or any(char not in "0123456789abcdef" for char in data.account_payload_sha256.lower())
    ):
        reasons.append("ACCOUNT_PAYLOAD_HASH_INVALID")
    if data.margin_mode != "ISOLATED":
        reasons.append("MARGIN_MODE_UNSUPPORTED")
    if data.position_side not in {"LONG", "SHORT"}:
        reasons.append("POSITION_SIDE_INVALID")
    max_age_valid = (
        isinstance(data.max_age_seconds, int)
        and not isinstance(data.max_age_seconds, bool)
        and data.max_age_seconds > 0
    )
    if not max_age_valid:
        reasons.append("MAX_AGE_INVALID")
    if (
        not isinstance(data.as_of, datetime)
        or data.as_of.tzinfo is None
        or data.as_of.utcoffset() is None
        or not isinstance(reference_time, datetime)
        or reference_time.tzinfo is None
        or reference_time.utcoffset() is None
    ):
        reasons.append("TIMESTAMP_INVALID")
    elif (reference_time - data.as_of).total_seconds() < -5:
        reasons.append("ACCOUNT_SNAPSHOT_FROM_FUTURE")
    elif max_age_valid and (reference_time - data.as_of).total_seconds() > data.max_age_seconds:
        reasons.append("ACCOUNT_SNAPSHOT_STALE")
    amounts = {
        "account_equity": data.account_equity,
        "available_margin": data.available_margin,
        "initial_margin": data.initial_margin,
        "maintenance_margin": data.maintenance_margin,
        "fee_reserve": data.fee_reserve,
    }
    for name, value in amounts.items():
        if not _valid_decimal(value, positive=name == "account_equity"):
            reasons.append(f"{name.upper()}_INVALID")
    if not _valid_decimal(data.mark_price, positive=True):
        reasons.append("MARK_PRICE_INVALID")
    if not _valid_decimal(data.liquidation_price, positive=True):
        reasons.append("LIQUIDATION_PRICE_INVALID")
    if (
        _valid_decimal(data.account_equity, positive=True)
        and _valid_decimal(data.initial_margin)
        and data.initial_margin > data.account_equity
    ):
        reasons.append("INITIAL_MARGIN_EXCEEDS_EQUITY")
    if reasons:
        return AccountRiskAssessment(False, "UNKNOWN", None, None, False, tuple(reasons))

    if data.position_side == "LONG":
        if data.liquidation_price >= data.mark_price:
            return AccountRiskAssessment(
                False, "UNKNOWN", None, None, False, ("LIQUIDATION_SIDE_INVALID",)
            )
        distance = (data.mark_price - data.liquidation_price) / data.mark_price * Decimal(10000)
    else:
        if data.liquidation_price <= data.mark_price:
            return AccountRiskAssessment(
                False, "UNKNOWN", None, None, False, ("LIQUIDATION_SIDE_INVALID",)
            )
        distance = (data.liquidation_price - data.mark_price) / data.mark_price * Decimal(10000)

    equity_buffer = data.account_equity - data.maintenance_margin - data.fee_reserve
    if equity_buffer <= 0:
        return AccountRiskAssessment(
            True,
            "CRITICAL",
            distance,
            equity_buffer,
            False,
            ("EQUITY_DOES_NOT_COVER_MAINTENANCE_AND_FEE_RESERVE",),
        )
    if data.available_margin <= 0:
        return AccountRiskAssessment(
            True,
            "CRITICAL",
            distance,
            equity_buffer,
            False,
            ("NO_AVAILABLE_MARGIN",),
        )
    if distance <= Decimal("100"):
        status, passed = "LIQUIDATION_NEAR", False
    elif distance <= Decimal("200"):
        status, passed = "CRITICAL", False
    elif distance <= Decimal("500"):
        status, passed = "WARNING", False
    else:
        status, passed = "NORMAL", True
    return AccountRiskAssessment(
        True,
        status,
        distance,
        equity_buffer,
        passed,
        (f"LIQUIDATION_DISTANCE_{status}",),
    )
