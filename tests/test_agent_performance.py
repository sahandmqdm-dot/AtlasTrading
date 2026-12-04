import pytest

from atlas.analysis.agent_performance import (
    AgentObservation,
    build_agent_performance_matrix,
)


def _rows(agent="trend_analysis", count=40, correct=True):
    return [
        AgentObservation(
            agent,
            "LONG",
            "LONG" if correct else "SHORT",
            "trend",
            f"2026-01-{(i % 28) + 1:02d}T00:00:00Z",
        )
        for i in range(count)
    ]


def test_performance_matrix_uses_conservative_bound_and_minimum_samples():
    matrix = build_agent_performance_matrix(_rows(count=10), minimum_samples=30)
    row = matrix.rows[0]
    assert row.samples == 10
    assert row.accuracy == 1.0
    assert row.eligible_for_weighting is False
    assert row.research_weight == 1.0


def test_sufficient_sample_produces_bounded_research_weight():
    matrix = build_agent_performance_matrix(_rows(count=40), minimum_samples=30)
    row = matrix.rows[0]
    assert row.eligible_for_weighting is True
    assert 0.75 <= row.research_weight <= 1.25
    assert row.lower_confidence_bound < row.accuracy
    assert "not applied" in matrix.scope


def test_multiple_agents_are_sorted_and_separated():
    observations = _rows("z_agent", 35) + _rows("a_agent", 35, False)
    matrix = build_agent_performance_matrix(observations)
    assert [row.agent for row in matrix.rows] == ["a_agent", "z_agent"]
    assert matrix.rows[0].accuracy == 0.0
    assert matrix.rows[1].accuracy == 1.0


@pytest.mark.parametrize("minimum", [0, -1, True])
def test_invalid_minimum_sample_count_rejected(minimum):
    with pytest.raises(ValueError):
        build_agent_performance_matrix([], minimum_samples=minimum)


def test_invalid_observation_rejected():
    bad = AgentObservation("agent", "HOLD", "LONG", "trend", "2026-01-01T00:00:00Z")
    with pytest.raises(ValueError, match="invalid"):
        build_agent_performance_matrix([bad])


def test_directional_metrics_expose_class_imbalance():
    observations = [
        AgentObservation("trend", "LONG", "LONG", "trend", f"2026-01-{i:02d}T00:00:00Z")
        for i in range(1, 21)
    ] + [
        AgentObservation("trend", "LONG", "SHORT", "trend", f"2026-02-{i:02d}T00:00:00Z")
        for i in range(1, 21)
    ]
    row = build_agent_performance_matrix(observations).rows[0]
    assert row.long_recall == 1.0
    assert row.short_recall == 0.0
    assert row.balanced_accuracy == 0.5



def test_directional_metrics_are_none_when_one_realized_class_missing():
    row = build_agent_performance_matrix(_rows(count=35)).rows[0]
    assert row.long_recall == 1.0
    assert row.short_recall is None
    assert row.balanced_accuracy is None


def test_research_weight_uses_balanced_accuracy_when_both_directions_present():
    observations = [
        AgentObservation("trend", "LONG", "LONG", "trend", f"2026-03-{i:02d}T00:00:00Z")
        for i in range(1, 29)
    ] + [
        AgentObservation("trend", "LONG", "SHORT", "trend", f"2026-04-{i:02d}T00:00:00Z")
        for i in range(1, 13)
    ]
    row = build_agent_performance_matrix(observations).rows[0]
    assert row.accuracy == 0.7
    assert row.balanced_accuracy == 0.5
    balanced_weight = row.research_weight
    majority_accuracy = build_agent_performance_matrix(_rows(count=40)).rows[0].research_weight
    assert balanced_weight < majority_accuracy


def test_empirical_bayes_shrinkage_moves_small_samples_toward_neutral():
    small = build_agent_performance_matrix(_rows(count=30), minimum_samples=30).rows[0]
    large = build_agent_performance_matrix(_rows(count=1000), minimum_samples=30).rows[0]
    assert small.shrunken_accuracy is not None
    assert 0.5 < small.shrunken_accuracy < 1.0
    assert large.shrunken_accuracy > small.shrunken_accuracy


def test_empirical_bayes_shrinkage_is_neutral_for_zero_skill():
    row = build_agent_performance_matrix(_rows(count=40, correct=False)).rows[0]
    assert row.shrunken_accuracy < 0.5
