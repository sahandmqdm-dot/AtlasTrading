from dataclasses import FrozenInstanceError

import pytest

from atlas.backtesting.strategies import StrategySignal, StrategySide
from atlas.research.strategy_contract import (
    StrategyContractError, StrategyDefinition, evaluate_strategy,
)


DATASET_HASH = "a" * 64


def snapshot(**overrides):
    value = {
        "as_of": "2026-12-03T12:05:00+00:00",
        "data_timestamp": "2026-12-03T12:00:00+00:00",
        "dataset_fingerprint": DATASET_HASH,
        "feature_version": "features-v1",
        "trend_strength": 0.8,
    }
    value.update(overrides)
    return value


def long_signal(ctx):
    return StrategySignal("trend", StrategySide.LONG, 0.75, ("EMA alignment",), "uptrend")


def definition(evaluator=long_signal, **overrides):
    values = {
        "strategy_id": "trend-core",
        "version": "1.0.0",
        "feature_version": "features-v1",
        "evidence_families": ("TREND", "STRUCTURE"),
        "evaluator": evaluator,
    }
    values.update(overrides)
    return StrategyDefinition(**values)


def test_normalizes_strategy_output_and_fingerprints_deterministically():
    result = evaluate_strategy(definition(), snapshot())
    again = evaluate_strategy(definition(), snapshot())
    assert result.side == "LONG"
    assert result.confidence == 0.75
    assert result.status == "RESEARCH_ONLY"
    assert result.execution_authorized is False
    assert result.output_fingerprint == again.output_fingerprint
    assert len(result.output_fingerprint) == 64
    assert result.evidence_families == ("TREND", "STRUCTURE")


def test_missing_or_mismatched_provenance_fails_closed():
    with pytest.raises(StrategyContractError, match="Missing snapshot provenance"):
        evaluate_strategy(definition(), {"trend_strength": 0.8})
    with pytest.raises(StrategyContractError, match="Feature version"):
        evaluate_strategy(definition(), snapshot(feature_version="features-v2"))
    with pytest.raises(StrategyContractError, match="SHA-256"):
        evaluate_strategy(definition(), snapshot(dataset_fingerprint="not-a-hash"))


def test_future_market_data_is_rejected():
    with pytest.raises(StrategyContractError, match="Future-dated"):
        evaluate_strategy(definition(), snapshot(data_timestamp="2026-12-03T12:06:00+00:00"))


def test_naive_timestamps_are_rejected():
    with pytest.raises(StrategyContractError, match="timezone-aware"):
        evaluate_strategy(definition(), snapshot(as_of="2026-12-03T12:05:00"))


def test_invalid_strategy_output_is_rejected():
    with pytest.raises(StrategyContractError, match="StrategySignal"):
        evaluate_strategy(definition(lambda ctx: {"side": "LONG"}), snapshot())
    with pytest.raises(StrategyContractError, match="confidence"):
        evaluate_strategy(definition(lambda ctx: StrategySignal(
            "bad", StrategySide.LONG, float("nan"), ("reason",), "uptrend"
        )), snapshot())
    with pytest.raises(StrategyContractError, match="failed"):
        evaluate_strategy(definition(lambda ctx: 1 / 0), snapshot())


def test_context_is_read_only_and_definition_families_are_validated():
    def mutating(ctx):
        ctx["trend_strength"] = 0.1
        return long_signal(ctx)

    with pytest.raises(StrategyContractError, match="failed"):
        evaluate_strategy(definition(mutating), snapshot())
    with pytest.raises(StrategyContractError, match="evidence_families"):
        definition(evidence_families=("TREND", "TREND"))


def test_evaluation_record_is_immutable():
    result = evaluate_strategy(definition(), snapshot())
    with pytest.raises(FrozenInstanceError):
        result.side = "SHORT"
