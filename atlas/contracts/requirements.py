"""Declarative strategy data needs and per-strategy fail-closed validation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum


class DataRequirement(str, Enum):
    FUNDING_RATE = "funding_rate"
    MARK_PRICE = "mark_price"
    INDEX_PRICE = "index_price"
    OPEN_INTEREST = "open_interest"
    LIQUIDATION_DATA = "liquidation_data"
    ORDER_BOOK = "order_book"


@dataclass(frozen=True, slots=True)
class StrategyRequirements:
    strategy_id: str
    required: frozenset[DataRequirement] = frozenset()
    optional: frozenset[DataRequirement] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.strategy_id, str) or not self.strategy_id.strip():
            raise ValueError("strategy_id cannot be empty")
        if not isinstance(self.required, frozenset) or not isinstance(self.optional, frozenset):
            raise TypeError("required and optional must be frozensets")
        if not all(isinstance(item, DataRequirement) for item in self.required | self.optional):
            raise TypeError("requirements must contain DataRequirement values")
        if self.required & self.optional:
            raise ValueError("a data requirement cannot be both required and optional")


@dataclass(frozen=True, slots=True)
class RequirementCheck:
    allowed: bool
    missing: tuple[DataRequirement, ...]
    available: tuple[DataRequirement, ...]


def validate_requirements(
    requirements: StrategyRequirements,
    context: Mapping[DataRequirement | str, object],
) -> RequirementCheck:
    """Stop only a strategy when its required context is absent or null."""
    if not isinstance(requirements, StrategyRequirements):
        raise TypeError("requirements must be a StrategyRequirements instance")
    if not isinstance(context, Mapping):
        raise TypeError("context must be a mapping")

    normalized = {
        key.value if isinstance(key, DataRequirement) else key: value
        for key, value in context.items()
    }
    relevant = requirements.required | requirements.optional
    available = tuple(
        sorted(
            (item for item in relevant if normalized.get(item.value) is not None),
            key=lambda item: item.value,
        )
    )
    missing = tuple(
        sorted(
            (item for item in requirements.required if normalized.get(item.value) is None),
            key=lambda item: item.value,
        )
    )
    return RequirementCheck(not missing, missing, available)
