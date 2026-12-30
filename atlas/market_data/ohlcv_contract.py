"""Versioned, provider-neutral contract for read-only Atlas OHLCV delivery."""

from __future__ import annotations

import re
from datetime import UTC, datetime

CONTRACT_ID = "atlas.ohlcv.read.v1"
SUPPORTED_TIMEFRAMES = frozenset(
    {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "1w"}
)
_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9_/-]{1,29}$")


def normalize_symbol(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("symbol is required")
    symbol = value.strip().upper()
    if not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError("symbol must be an exact provider symbol using A-Z, 0-9, _, / or -")
    return symbol


def normalize_timeframe(value: str) -> str:
    if not isinstance(value, str) or value.strip() not in SUPPORTED_TIMEFRAMES:
        allowed = ", ".join(sorted(SUPPORTED_TIMEFRAMES))
        raise ValueError("timeframe must be one of " + allowed)
    return value.strip()


def parse_utc_bound(value: str | None, field_name: str) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed.astimezone(UTC)


def timeframe_milliseconds(value: str) -> int:
    value = normalize_timeframe(value)
    unit = value[-1]
    amount = int(value[:-1])
    scale = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}[unit]
    return amount * scale


CLOCK_AUTHORITY_EVIDENCE_REQUIRED_FIELDS = (
    "clock_authority_evidence_id",
    "clock_sync_status",
    "clock_policy_status",
    "clock_source",
)
CLOCK_AUTHORITY_REQUIRED_POLICY_STATUS = "PASS_FOR_LOCAL_TIMESTAMPING"
