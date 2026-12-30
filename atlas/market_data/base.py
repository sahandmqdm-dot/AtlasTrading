"""Provider-neutral market data models and interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    spot_ohlcv: bool = False
    spot_ticker: bool = False
    futures_ohlcv: bool = False
    funding_rate: bool = False
    open_interest: bool = False
    liquidations: bool = False
    order_book: bool = False
    public_trades: bool = False


@dataclass(frozen=True, slots=True)
class OHLCV:
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    symbol: str
    timeframe: str
    source: str
    source_event_id: str | None = None
    received_at: datetime | None = None
    processed_at: datetime | None = None
    timestamp_precision: str | None = None
    # OHLCV timestamps represent candle open time, not trade/event publication time.
    timestamp_semantics: str = "CANDLE_OPEN_TIME"
    source_clock: str = "EXCHANGE"
    source_timezone: str = "UTC"
    raw_payload_hash: str | None = None
    # Canonical quote denomination for prices; None means legacy/unverified.
    quote_unit: str | None = None
    # Native denomination returned by the source endpoint before normalization.
    source_price_unit: str | None = None
    # Explicit, auditable conversion applied at the adapter boundary.
    normalization: str | None = None
    raw_payload: bytes | None = None
    source_endpoint: str | None = None
    observed_at: datetime | None = None
    available_at: datetime | None = None
    source_timestamp_kind: str | None = None
    source_event_id_kind: str | None = None
    volume_unit: str | None = None


class MarketDataProvider(ABC):
    """Read-only provider contract. Deliberately contains no order methods."""

    name: str

    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        raise NotImplementedError

    @abstractmethod
    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200) -> list[OHLCV]:
        raise NotImplementedError

    def health(self) -> dict[str, Any]:
        return {"provider": self.name, "status": "unknown"}
