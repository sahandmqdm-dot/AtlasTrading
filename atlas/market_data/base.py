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


@dataclass(frozen=True, slots=True)
class FundingRateRecord:
    """Historical settled funding rate; mark price is intentionally separate."""

    timestamp: datetime
    rate: Decimal
    symbol: str
    source: str
    rate_kind: str = "realized"

    def __post_init__(self) -> None:
        if (
            not isinstance(self.timestamp, datetime)
            or self.timestamp.tzinfo is None
            or self.timestamp.utcoffset() is None
        ):
            raise ValueError("funding timestamp must be timezone-aware")
        if not isinstance(self.rate, Decimal) or not self.rate.is_finite():
            raise ValueError("funding rate must be a finite Decimal")
        if (
            not isinstance(self.symbol, str) or not self.symbol.strip()
            or not isinstance(self.source, str) or not self.source.strip()
        ):
            raise ValueError("symbol and source are required")
        if self.rate_kind != "realized":
            raise ValueError("only realized settlement rates are accepted")


class MarketDataProvider(ABC):
    """Read-only provider contract. Deliberately contains no order methods."""

    name: str

    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        raise NotImplementedError

    @abstractmethod
    def fetch_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 200
    ) -> list[OHLCV]:
        raise NotImplementedError

    def health(self) -> dict[str, Any]:
        return {"provider": self.name, "status": "unknown"}
