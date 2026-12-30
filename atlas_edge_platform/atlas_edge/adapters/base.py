from abc import ABC, abstractmethod
from dataclasses import dataclass
@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    rest_orderbook: bool = False
    websocket_orderbook: bool = False
    trades: bool = False
    candles: bool = False
    instruments: bool = False
    market_types: tuple[str,...] = ("UNKNOWN",)
    requires_auth: bool = False
class PublicMarketAdapter(ABC):
    venue: str
    capabilities: AdapterCapabilities
    @abstractmethod
    def fetch_orderbook(self, symbol): raise NotImplementedError
    @abstractmethod
    def normalize_orderbook(self, symbol, payload): raise NotImplementedError