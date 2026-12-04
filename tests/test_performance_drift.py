from datetime import datetime, timedelta, timezone

import pytest

from atlas.analysis.agent_performance import AgentObservation
from atlas.analysis.performance_drift import detect_performance_drift



def _series(agent, outcomes, start=None):
    start = start or datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = []
    for index, correct in enumerate(outcomes):
        ts = (start + timedelta(minutes=index)).isoformat()
        result.append(AgentObservation(agent, "LONG", "LONG" if correct else "SHORT", "trend", ts))
    return result



def test_drift_detected_after_sustained_accuracy_drop():
    report = detect_performance_drift(_series("scout", [False] * 40 + [True] * 40 + [False] * 40), window_size=40)[0]
    assert report.status == "drift_detected"
    assert report.baseline_accuracy == 1.0
    assert report.recent_accuracy == 0.0
    assert report.research_only is True



def test_stable_accuracy_does_not_trigger_drift():
    outcomes = [i % 5 != 0 for i in range(120)]
    report = detect_performance_drift(_series("scout", outcomes), window_size=40)[0]
    assert report.status == "stable_or_unconfirmed"



def test_insufficient_samples_reported_not_alerted():
    report = detect_performance_drift(_series("scout", [True] * 50), window_size=40)[0]
    assert report.status == "insufficient_data"
    assert report.accuracy_delta is None



def test_agent_groups_sorted_and_timestamp_ordered():
    observations = _series("z", [True] * 60 + [False] * 60) + _series("a", [True] * 120)
    # Reverse input ordering: detector must still use timestamps.
    reports = detect_performance_drift(list(reversed(observations)), window_size=40)
    assert [item.agent for item in reports] == ["a", "z"]
    assert reports[1].status == "drift_detected"



def test_invalid_window_and_timestamp_rejected():
    with pytest.raises(ValueError):
        detect_performance_drift([], window_size=1)
    bad = AgentObservation("scout", "LONG", "LONG", "trend", "not-a-date")
    with pytest.raises(ValueError, match="ISO-8601"):
        detect_performance_drift([bad])


def test_naive_and_timezone_aware_iso_timestamps_are_normalized():
    records = _series("scout", [True] * 40 + [False] * 40)
    records[0] = AgentObservation("scout", "LONG", "LONG", "trend", "2026-01-01T00:00:00")
    records[1] = AgentObservation("scout", "LONG", "LONG", "trend", "2026-01-01T00:01:00+02:00")
    report = detect_performance_drift(records, window_size=40)[0]
    assert report.status == "drift_detected"


def test_duplicate_timestamp_for_same_agent_rejected_to_prevent_sample_inflation():
    row = AgentObservation("scout", "LONG", "LONG", "trend", "2026-01-01T00:00:00Z")
    duplicate = AgentObservation("scout", "SHORT", "SHORT", "trend", "2026-01-01T00:00:00+00:00")
    with pytest.raises(ValueError, match="duplicate evaluated_at"):
        detect_performance_drift([row, duplicate])


def test_same_timestamp_allowed_for_different_agents():
    ts = "2026-01-01T00:00:00Z"
    rows = [AgentObservation("a", "LONG", "LONG", "trend", ts),
            AgentObservation("b", "LONG", "SHORT", "trend", ts)]
    reports = detect_performance_drift(rows)
    assert len(reports) == 2
    assert all(r.status == "insufficient_data" for r in reports)
