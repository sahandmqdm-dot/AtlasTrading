"""Explicit market identity for dashboard/data routing.

Display-currency conversion is deliberately separate from market selection.
This module is a pure validation contract; it does not fetch data or authorize
trading. Spot contexts never expose derivatives-only capabilities.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class MarketMode(StrEnum):
    FUTURES_USDT = "FUTURES_USDT"
    SPOT_IRT = "SPOT_IRT"
    SPOT_USDT = "SPOT_USDT"


@dataclass(frozen=True, slots=True)
class MarketContext:
    mode: MarketMode
    symbol: str
    base: str
    quote: str
    market_type: str
    provider_scope: tuple[str, ...]
    supports_mark_price: bool
    supports_funding: bool
    supports_open_interest: bool
    supports_derivatives_risk: bool
    supports_spot_ohlcv: bool
    supports_spot_ticker: bool
    supports_order_book: bool
    provider_routes: tuple[tuple[str, tuple[str, ...]], ...]

    @classmethod
    def create(cls, mode: str | MarketMode, symbol: str) -> MarketContext:
        try:
            selected = (
                mode if isinstance(mode, MarketMode)
                else MarketMode(str(mode).strip().upper())
            )
        except ValueError as exc:
            raise ValueError("Unsupported market mode") from exc

        if not isinstance(symbol, str):
            raise ValueError("symbol must be a string")
        normalized = symbol.strip().upper().replace("/", "").replace("-", "")
        if not re.fullmatch(r"[A-Z0-9]{5,24}", normalized):
            raise ValueError("Invalid market symbol")

        if selected is MarketMode.FUTURES_USDT:
            if not normalized.endswith("USDT") or len(normalized) <= 4:
                raise ValueError("USDT perpetual symbols must end with USDT")
            return cls(selected, normalized, normalized[:-4], "USDT",
                       "linear_perpetual", ("bitget", "bybit", "okx"),
                       True, True, True, True, False, False, False, ())

        quote = "IRT" if selected is MarketMode.SPOT_IRT else "USDT"
        if not normalized.endswith(quote) or len(normalized) <= len(quote):
            raise ValueError(f"{quote} spot symbols must end with {quote}")
        providers = ("nobitex", "ramzinex") if quote == "IRT" else ("nobitex",)
        # Ramzinex exposes an all-market-pairs snapshot, not a per-symbol
        # fetch_ticker method. Keep that contract distinct from spot_ticker.
        provider_routes = (
            ("spot_ticker", ("nobitex",)),
            ("spot_market_pairs_snapshot", ("ramzinex",) if quote == "IRT" else ()),
            ("spot_ohlcv", ("nobitex",)),
            ("order_book", ("nobitex",)),
        )
        return cls(
            selected, normalized, normalized[:-len(quote)], quote, "spot",
            providers, False, False, False, False, True, True, True, provider_routes,
        )

    @property
    def is_spot(self) -> bool:
        return self.market_type == "spot"

    def as_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "symbol": self.symbol,
            "base": self.base,
            "quote": self.quote,
            "market_type": self.market_type,
            "provider_scope": list(self.provider_scope),
            "provider_routes": {key: list(value) for key, value in self.provider_routes},
            "capabilities": {
                "mark_price": self.supports_mark_price,
                "funding": self.supports_funding,
                "open_interest": self.supports_open_interest,
                "derivatives_risk": self.supports_derivatives_risk,
                "spot_ohlcv": self.supports_spot_ohlcv,
                "spot_ticker": self.supports_spot_ticker,
                "order_book": self.supports_order_book,
            },
        }
