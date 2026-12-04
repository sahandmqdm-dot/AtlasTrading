from datetime import UTC, datetime

import pytest

from atlas.ui.timezone import format_tehran, to_tehran


def test_utc_timestamp_is_converted_to_tehran_with_half_hour_offset():
    source = datetime(2026, 11, 28, 0, 0, tzinfo=UTC)
    local = to_tehran(source)
    assert local.isoformat() == "2026-11-28T03:30:00+03:30"
    assert format_tehran(source) == "2026-11-28 03:30:00 IRST"


def test_tehran_timezone_has_no_dst_shift_between_winter_and_summer():
    winter = to_tehran(datetime(2026, 1, 1, tzinfo=UTC))
    summer = to_tehran(datetime(2026, 7, 1, tzinfo=UTC))
    assert winter.utcoffset() == summer.utcoffset()
    assert winter.utcoffset().total_seconds() == 3.5 * 3600


def test_naive_timestamp_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        to_tehran(datetime(2026, 11, 28))
