"""Conservative cross-venue futures price-consistency diagnostics.

Only same-quote linear perpetual mark prices are compared. Funding and open
interest are intentionally not compared without settlement/contract normalization.
"""
from __future__ import annotations
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation


class CrossVenueDataError(ValueError):
    pass


def _decimal(value, field):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CrossVenueDataError(f"invalid {field}") from exc
    if not result.is_finite() or result <= 0:
        raise CrossVenueDataError(f"invalid {field}")
    return result


def _timestamp(value, field):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise CrossVenueDataError(f"invalid {field} timestamp") from exc
    if result.tzinfo is None:
        raise CrossVenueDataError(f"{field} timestamp must be timezone-aware")
    return result.astimezone(timezone.utc)


def compare_linear_marks(left: dict, right: dict, *, max_skew_seconds: float = 5.0,
                         max_age_seconds: float = 10.0, now: datetime | None = None) -> dict:
    if max_skew_seconds < 0 or max_age_seconds <= 0:
        raise ValueError("invalid timestamp policy")
    if left.get("source") == right.get("source"):
        raise CrossVenueDataError("cross-venue comparison requires independent providers")
    if left.get("symbol") != right.get("symbol"):
        raise CrossVenueDataError("symbol mismatch")
    if left.get("market_type", "linear") != "linear" or right.get("market_type", "linear") != "linear":
        raise CrossVenueDataError("only linear perpetual markets can be compared")
    if left.get("quote", "USDT") != right.get("quote", "USDT"):
        raise CrossVenueDataError("quote currency mismatch")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    lt = _timestamp(left.get("timestamp"), "left")
    rt = _timestamp(right.get("timestamp"), "right")
    la, ra = (now.astimezone(timezone.utc)-lt).total_seconds(), (now.astimezone(timezone.utc)-rt).total_seconds()
    if min(la, ra) < -5:
        raise CrossVenueDataError("future-dated mark snapshot")
    if max(la, ra) > max_age_seconds:
        status = "BLOCKED_STALE_MARK"
    elif abs((lt-rt).total_seconds()) > max_skew_seconds:
        status = "BLOCKED_TIMESTAMP_SKEW"
    else:
        status = "COMPARABLE_DIAGNOSTIC_ONLY"
    lp, rp = _decimal(left.get("mark_price"), "left mark"), _decimal(right.get("mark_price"), "right mark")
    midpoint = (lp + rp) / Decimal(2)
    divergence_bps = abs(lp-rp) / midpoint * Decimal(10000)
    return {
        "symbol": left["symbol"], "providers": [left["source"], right["source"]],
        "left_mark": str(lp), "right_mark": str(rp),
        "divergence_bps": float(divergence_bps),
        "left_age_seconds": round(la, 3), "right_age_seconds": round(ra, 3),
        "timestamp_skew_seconds": round(abs((lt-rt).total_seconds()), 3),
        "status": status, "signal_transferable": False,
        "note": "Diagnostic only; does not establish executable arbitrage or comparable funding/OI units.",
    }
