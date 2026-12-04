from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from atlas.analysis.vwap import calculate_vwap, vwap_distance_pct


def frame(prices, volumes=None, start=None):
    p = np.asarray(prices, dtype=float)
    v = np.ones(len(p)) if volumes is None else np.asarray(volumes, dtype=float)
    ts = [start + timedelta(minutes=i) for i in range(len(p))] if start else None
    data = {"high": p + 1, "low": p - 1, "close": p, "volume": v}
    if ts:
        data["timestamp"] = ts
    return pd.DataFrame(data)


def test_cumulative_vwap_is_volume_weighted():
    out = calculate_vwap(frame([10, 20], [1, 3]))
    expected = ((10 * 1) + (20 * 3)) / 4
    assert out.vwap.iloc[-1] == pytest.approx(expected)
    assert out.valid.iloc[-1]


def test_zero_volume_is_invalid_until_volume_arrives():
    out = calculate_vwap(frame([10, 11], [0, 2]))
    assert not out.valid.iloc[0]
    assert np.isnan(out.vwap.iloc[0])
    assert out.vwap.iloc[1] == pytest.approx(11)


def test_session_and_anchored_start_are_explicit_and_timezone_aware():
    start = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    data = frame([10, 20, 30], [100, 1, 1], start)
    out = calculate_vwap(data, mode="anchored", start_time=start + timedelta(minutes=1))
    assert np.isnan(out.vwap.iloc[0])
    assert out.vwap.iloc[1] == pytest.approx(20)
    assert out.vwap.iloc[2] == pytest.approx(25)


def test_rolling_vwap_drops_old_observations():
    out = calculate_vwap(frame([10, 20, 30], [1, 1, 1]), mode="rolling", window=2)
    assert out.vwap.iloc[-1] == pytest.approx(25)


def test_bands_are_ordered_and_distance_signed():
    out = calculate_vwap(frame([10, 20, 30]))
    assert out.upper_1.iloc[-1] >= out.vwap.iloc[-1] >= out.lower_1.iloc[-1]
    assert vwap_distance_pct(110, 100) == pytest.approx(10)
    assert vwap_distance_pct(90, 100) == pytest.approx(-10)


@pytest.mark.parametrize("kwargs", [
    {"mode": "anchored"},
    {"mode": "anchored", "start_time": datetime(2026, 1, 1)},
    {"mode": "rolling", "window": 0},
])
def test_invalid_mode_parameters_rejected(kwargs):
    data = frame([10, 11], start=datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(ValueError):
        calculate_vwap(data, **kwargs)


def test_invalid_volume_and_timestamp_rejected():
    data = frame([10, 11], [-1, 2], datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(ValueError):
        calculate_vwap(data)
    bad_time = frame([10, 11], [1, 1], datetime(2026, 1, 1, tzinfo=UTC))
    bad_time.loc[1, "timestamp"] = bad_time.loc[0, "timestamp"]
    with pytest.raises(ValueError):
        calculate_vwap(bad_time, mode="anchored", start_time=datetime(2026, 1, 1, tzinfo=UTC))


def test_daily_session_vwap_resets_at_explicit_utc_boundary():
    start = datetime(2026, 12, 1, 23, 58, tzinfo=UTC)
    data = frame([10, 20, 30, 40], [1, 1, 1, 1], start)
    out = calculate_vwap(data, mode="session", session_start_hour_utc=0)
    assert out.vwap.iloc[0] == pytest.approx(10)
    assert out.vwap.iloc[1] == pytest.approx(15)
    assert out.vwap.iloc[2] == pytest.approx(30)
    assert out.vwap.iloc[3] == pytest.approx(35)


def test_session_vwap_supports_non_midnight_utc_anchor():
    start = datetime(2026, 12, 1, 7, 59, tzinfo=UTC)
    data = frame([10, 20, 30], [1, 1, 1], start)
    out = calculate_vwap(data, mode="session", session_start_hour_utc=8)
    assert out.vwap.iloc[0] == pytest.approx(10)
    assert out.vwap.iloc[1] == pytest.approx(20)
    assert out.vwap.iloc[2] == pytest.approx(25)
