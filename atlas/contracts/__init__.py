"""Shared data contracts used across Atlas analysis and risk layers."""

from atlas.contracts.market_data import CandleContract, GapReport, detect_gaps
from atlas.contracts.requirements import DataRequirement, RequirementCheck, StrategyRequirements, validate_requirements

__all__ = [
    "CandleContract", "DataRequirement", "GapReport", "RequirementCheck",
    "StrategyRequirements", "detect_gaps", "validate_requirements",
]
