from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from atlas.market_data.clock_drift_monitor import summarize_clock_samples


def _sample(index: int, *, offset: str, rtt: str) -> dict[str, str]:
    recorded = datetime(2026, 12, 15, tzinfo=UTC) + timedelta(seconds=index * 10)
    return {
        "provider": "okx",
        "status": "MEASURED",
        "provider_time": recorded.isoformat(),
        "local_midpoint": recorded.isoformat(),
        "offset_ms": offset,
        "round_trip_ms": rtt,
        "uncertainty_ms": str(float(rtt) / 2),
        "recorded_at": recorded.isoformat(),
    }


def test_empty_clock_window_is_unknown_and_non_authorizing():
    result = summarize_clock_samples([])
    assert result["status"] == "UNKNOWN"
    assert result["sample_count"] == 0
    assert result["metrics"] is None
    assert result["execution_authorized"] is False
    assert result["pit_gate_passed"] is False


def test_clock_summary_reports_robust_statistics_without_threshold_classification():
    samples = [
        _sample(0, offset="1", rtt="10"),
        _sample(1, offset="2", rtt="20"),
        _sample(2, offset="100", rtt="30"),
    ]
    result = summarize_clock_samples(samples, now=datetime(2026, 12, 15, 0, 0, 30, tzinfo=UTC))
    assert result["status"] == "POLICY_NOT_CONFIGURED"
    assert result["classification"] == "NOT_EVALUATED"
    assert result["thresholds"] is None
    assert result["sample_count"] == 3
    assert result["metrics"]["offset_median_ms"] == 2.0
    assert result["metrics"]["offset_mad_ms"] == 1.0
    assert result["metrics"]["offset_max_abs_ms"] == 100.0
    assert result["metrics"]["rtt_median_ms"] == 20.0
    assert result["metrics"]["rtt_p95_ms"] == 29.0
    assert result["metrics"]["window_span_seconds"] == 20.0
    assert result["metrics"]["latest_sample_age_seconds"] == 10.0
    assert result["execution_authorized"] is False
    assert result["pit_certified"] is False


def test_clock_summary_rejects_mixed_provider_and_invalid_rtt():
    with pytest.raises(ValueError, match="provider"):
        summarize_clock_samples([_sample(0, offset="1", rtt="10") | {"provider": "bybit"}])
    with pytest.raises(ValueError, match="RTT"):
        summarize_clock_samples([_sample(0, offset="1", rtt="10") | {"uncertainty_ms": "1"}])


def test_clock_summary_requires_timezone_aware_now():
    with pytest.raises(ValueError, match="timezone-aware"):
        summarize_clock_samples([_sample(0, offset="1", rtt="10")], now=datetime(2026, 12, 15))
