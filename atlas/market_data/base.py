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
