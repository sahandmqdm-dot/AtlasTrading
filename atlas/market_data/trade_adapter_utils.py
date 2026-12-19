"""Shared, lossless-normalization helpers for public trade REST adapters."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from atlas.market_data.trade_integrity import TradeObservation


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"invalid trade {field}") from exc
    if not result.is_finite():
        raise ValueError(f"non-finite trade {field}")
    return result


def _unix_ms(value: Any) -> datetime:
    if isinstance(value, bool):
        raise ValueError("trade timestamp must be Unix milliseconds")
    try:
        stamp = int(str(value))
        if stamp <= 0:
            raise ValueError("trade timestamp must be positive")
        return datetime.fromtimestamp(stamp / 1000, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise ValueError("invalid trade timestamp (expected Unix milliseconds)") from exc


def build_trade_observation(
    *,
    source: str,
    instrument: str,
    channel: str,
    row: dict[str, Any],
    trade_id: Any,
    event_time_ms: Any,
    price: Any,
    quantity: Any,
    side: Any,
    received_at: datetime,
    processed_at: datetime,
    source_clock: str,
) -> TradeObservation:
    """Map one documented provider row without inventing missing exchange IDs."""
    if not isinstance(row, dict):
        raise ValueError("trade row must be an object")
    normalized_side = str(side).strip().lower()
    if normalized_side not in {"buy", "sell"}:
        raise ValueError("invalid trade side")
    if trade_id is None or str(trade_id).strip() == "":
        normalized_id = None
    else:
        normalized_id = str(trade_id).strip()
    raw = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return TradeObservation(
        source=source,
        instrument=instrument,
        channel=channel,
        trade_id=normalized_id,
        event_time=_unix_ms(event_time_ms),
        received_at=received_at,
        processed_at=processed_at,
        timestamp_precision="ms",
        price=_decimal(price, "price"),
        quantity=_decimal(quantity, "quantity"),
        side=normalized_side,
        source_clock=source_clock,
        source_timezone="UTC",
        sequence=None,
        raw_payload_hash=digest,
        raw_payload=dict(row),
    )
