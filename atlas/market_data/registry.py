"""Explicit provider registry; unsupported providers fail closed."""

from __future__ import annotations

from atlas.market_data.base import MarketDataProvider


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, MarketDataProvider] = {}

    def register(self, provider: MarketDataProvider) -> None:
        key = provider.name.strip().lower()
        if not key:
            raise ValueError("Provider name cannot be empty")
        if key in self._providers:
            raise ValueError(f"Provider already registered: {key}")
        self._providers[key] = provider

    def get(self, name: str) -> MarketDataProvider:
        key = name.strip().lower()
        try:
            return self._providers[key]
        except KeyError as exc:
            raise LookupError(f"Market data provider is not registered: {key}") from exc

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers))
