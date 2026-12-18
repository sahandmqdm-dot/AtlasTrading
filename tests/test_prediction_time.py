from datetime import UTC, datetime, timedelta
import pytest
from atlas.trading.prediction_time import evaluate_target_timing
ISSUED = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)
def evaluate(*, elapsed=None, observed_hours=24, expiry_hours=24):
    hit = ISSUED + timedelta(hours=elapsed) if elapsed is not None else None
    return evaluate_target_timing(issued_at=ISSUED, observed_at=ISSUED + timedelta(hours=observed_hours), hit_at=hit, expected_min_seconds=2*3600, expected_max_seconds=5*3600, expiry_seconds=expiry_hours*3600)
def test_target_hit_inside_expected_window_is_on_time():
    result=evaluate(elapsed=3); assert result.status=="ON_TIME"; assert result.elapsed_seconds==10800; assert result.signed_error_seconds==-1800; assert result.within_expiry
def test_target_hit_before_expected_window_is_early():
    assert evaluate(elapsed=1).status=="EARLY"
def test_target_hit_after_window_but_before_expiry_is_late():
    result=evaluate(elapsed=8); assert result.status=="LATE"; assert result.signed_error_seconds==16200
def test_target_hit_after_expiry_does_not_count_as_valid_hit():
    result=evaluate(elapsed=25,observed_hours=26,expiry_hours=24); assert result.status=="AFTER_EXPIRY"; assert not result.within_expiry
def test_unhit_target_is_pending_then_expires():
    assert evaluate(elapsed=None,observed_hours=12).status=="PENDING"; assert evaluate(elapsed=None,observed_hours=24).status=="EXPIRED"
def test_invalid_time_ranges_and_naive_timestamps_are_rejected():
    with pytest.raises(ValueError,match="cannot exceed"):
        evaluate_target_timing(issued_at=ISSUED,observed_at=ISSUED,hit_at=None,expected_min_seconds=10,expected_max_seconds=5,expiry_seconds=20)
    with pytest.raises(ValueError,match="timezone-aware"):
        evaluate_target_timing(issued_at=datetime(2026,12,14),observed_at=ISSUED,hit_at=None,expected_min_seconds=1,expected_max_seconds=2,expiry_seconds=3)
