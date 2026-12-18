from __future__ import annotations

from datetime import UTC, datetime, timedelta

from atlas.market_data.time_health_gate import (
    evaluate_time_health_gate,
    parse_w32tm_status,
)

NOW = datetime(2026, 12, 16, 23, 30, tzinfo=UTC)


def _windows(**changes):
    values = {
        "synchronized": True,
        "source": "time.google.com",
        "stratum": 2,
        "last_successful_sync_at": (NOW - timedelta(seconds=30)).isoformat(),
    }
    values.update(changes)
    return values


def _samples(**changes):
    rows = []
    for index in range(5):
        row = {
            "provider": "timeapi_io",
            "recorded_at": (NOW - timedelta(seconds=24 - index * 6)).isoformat(),
            "offset_ms": "12.0",
            "round_trip_ms": "100.0",
            "uncertainty_ms": "100.0",
        }
        row.update(changes)
        rows.append(row)
    return rows


def test_gate_passes_only_for_local_timestamping_not_pit():
    result = evaluate_time_health_gate(_samples(), _windows(), now=NOW)
    assert result["status"] == "PASS_FOR_LOCAL_TIMESTAMPING"
    assert result["timestamp_ingestion_allowed"] is True
    assert result["pit_certified"] is False
    assert result["pit_gate_passed"] is False
    assert result["execution_authorized"] is False


def test_unsynchronized_windows_time_fails_closed():
    result = evaluate_time_health_gate(
        _samples(), _windows(synchronized=False), now=NOW
    )
    assert result["status"] == "BLOCKED"
    assert "WINDOWS_TIME_NOT_SYNCHRONIZED" in result["reasons"]


def test_cmos_clock_source_fails_closed():
    result = evaluate_time_health_gate(
        _samples(), _windows(source="Local CMOS Clock"), now=NOW
    )
    assert "WINDOWS_TIME_SOURCE_UNTRUSTED" in result["reasons"]


def test_stale_samples_and_high_offset_fail_closed():
    samples = _samples(offset_ms="150.0")
    result = evaluate_time_health_gate(samples, _windows(), now=NOW)
    assert "CLOCK_OFFSET_OUT_OF_TOLERANCE" in result["reasons"]


def test_insufficient_sample_window_fails_closed():
    samples = _samples()
    samples = [
        {**row, "recorded_at": (NOW - timedelta(seconds=5 - i)).isoformat()}
        for i, row in enumerate(samples)
    ]
    result = evaluate_time_health_gate(samples, _windows(), now=NOW)
    assert "HTTPS_SAMPLE_WINDOW_TOO_SHORT" in result["reasons"]


def test_missing_ntp_sync_timestamp_fails_closed():
    result = evaluate_time_health_gate(
        _samples(), _windows(last_successful_sync_at=""), now=NOW
    )
    assert "WINDOWS_TIME_LAST_SYNC_MISSING" in result["reasons"]


def test_bad_rtt_uncertainty_relationship_is_rejected():
    samples = _samples(uncertainty_ms="10")
    result = evaluate_time_health_gate(samples, _windows(), now=NOW)
    assert "HTTPS_SAMPLE_UNCERTAINTY_INVALID" in result["reasons"]


def test_parse_w32tm_status_requires_real_sync():
    text = (
        "Leap Indicator: 0(no warning)\n"
        "Stratum: 2 (secondary reference - syncd by (S)NTP)\n"
        "Last Successful Sync Time: 12/16/2026 3:29:30 PM\n"
        "Source: time.google.com,0x8\n"
    )
    parsed = parse_w32tm_status(text, now=NOW)
    assert parsed["synchronized"] is True
    assert parsed["stratum"] == 2
    assert parsed["source"] == "time.google.com,0x8"


def test_parse_w32tm_status_includes_actual_poll_interval():
    text = (
        "Leap Indicator: 0(no warning)\n"
        "Stratum: 3 (secondary reference - syncd by (S)NTP)\n"
        "Last Successful Sync Time: 12/17/2026 4:11:47 AM\n"
        "Source: pool.ntp.org,0x1\n"
        "Poll Interval: 10 (1024s)\n"
    )
    parsed = parse_w32tm_status(text, now=datetime(2026, 12, 17, 12, 0, tzinfo=UTC))
    assert parsed["poll_interval_seconds"] == 1024


def test_parse_w32tm_status_cmos_is_not_synchronized():
    text = (
        "Leap Indicator: 3(not synchronized)\n"
        "Stratum: 0 (unspecified)\n"
        "Last Successful Sync Time: unspecified\n"
        "Source: Local CMOS Clock\n"
    )
    parsed = parse_w32tm_status(text, now=NOW)
    assert parsed["synchronized"] is False


def test_parse_w32tm_status_includes_root_delay_and_dispersion():
    text = (
        "Leap Indicator: 0(no warning)\n"
        "Stratum: 3 (secondary reference - syncd by (S)NTP)\n"
        "Root Delay: 0.1107255s\n"
        "Root Dispersion: 8.2782704s\n"
        "Last Successful Sync Time: 12/17/2026 8:22:50 PM\n"
        "Source: 194.225.150.25,0x8\n"
        "Poll Interval: 10 (1024s)\n"
    )
    parsed = parse_w32tm_status(text, now=datetime(2026, 12, 17, 17, 0, tzinfo=UTC))
    assert parsed["root_delay_seconds"] == 0.1107255
    assert parsed["root_dispersion_seconds"] == 8.2782704
