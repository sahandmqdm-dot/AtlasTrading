"""Presentation-only timezone helpers. Internal market timestamps remain UTC."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

TEHRAN_TZ = ZoneInfo("Asia/Tehran")


def to_tehran(value: datetime) -> datetime:
    """Convert an aware timestamp to Tehran local time; reject ambiguous naive values."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(TEHRAN_TZ)


def format_tehran(value: datetime | str, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """Format an aware datetime/ISO timestamp as Tehran local time."""
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    return f"{to_tehran(parsed).strftime(fmt)} IRST"
