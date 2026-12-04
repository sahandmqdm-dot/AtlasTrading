from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
import pytest

from atlas.analysis.regime_transition_tracker import RegimeTransitionTracker


def report(regime, confidence=0.8):
    return SimpleNamespace(regime=regime, confidence=confidence)


def ts(n):
    return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=n)


def test_transition_requires_multiple_confirmations():
    tracker = RegimeTransitionTracker("RANGE", required_confirmations=3)
    assert not tracker.update(report("TREND"), ts(0)).changed
    assert tracker.update(report("TREND"), ts(1)).candidate_count == 2
    result = tracker.update(report("TREND"), ts(2))
    assert result.changed and result.current_regime == "TREND"
    assert result.candidate_regime is None


def test_duplicate_and_out_of_order_timestamps_do_not_advance():
    tracker = RegimeTransitionTracker("RANGE", required_confirmations=2)
    tracker.update(report("TREND"), ts(2))
    dup = tracker.update(report("TREND"), ts(2))
    old = tracker.update(report("TREND"), ts(1))
    assert dup.duplicate_timestamp and dup.candidate_count == 1
    assert old.stale_timestamp and old.candidate_count == 1


def test_low_confidence_and_transition_reset_candidate():
    tracker = RegimeTransitionTracker("RANGE", required_confirmations=2)
    tracker.update(report("TREND"), ts(0))
    reset = tracker.update(report("TREND", 0.2), ts(1))
    assert reset.candidate_count == 0
    tracker.update(report("TREND"), ts(2))
    reset2 = tracker.update(report("TRANSITION"), ts(3))
    assert reset2.candidate_regime is None


def test_candidate_switch_resets_counter_and_gap_resets():
    tracker = RegimeTransitionTracker("RANGE", required_confirmations=3, max_gap_seconds=120)
    tracker.update(report("TREND"), ts(0))
    switched = tracker.update(report("BREAKOUT"), ts(1))
    assert switched.candidate_regime == "BREAKOUT" and switched.candidate_count == 1
    gap = tracker.update(report("BREAKOUT"), ts(10))
    assert gap.candidate_count == 1 and not gap.changed


def test_current_regime_reaffirmation_clears_candidate():
    tracker = RegimeTransitionTracker("RANGE", required_confirmations=2)
    tracker.update(report("TREND"), ts(0))
    current = tracker.update(report("RANGE"), ts(1))
    assert current.current_regime == "RANGE"
    assert current.candidate_regime is None


def test_invalid_inputs_fail_closed():
    tracker = RegimeTransitionTracker()
    with pytest.raises(ValueError):
        tracker.update(report("NOT_A_REGIME"), ts(0))
    with pytest.raises(ValueError):
        tracker.update(report("TREND"), datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        RegimeTransitionTracker(required_confirmations=0)
