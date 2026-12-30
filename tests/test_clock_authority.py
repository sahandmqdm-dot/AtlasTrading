from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from atlas.market_data.clock_authority.consensus import build_consensus
from atlas.market_data.clock_authority.journal import ClockAuthorityJournal
from atlas.market_data.clock_authority.models import ClockObservation, ClockSource
from atlas.market_data.clock_authority.policy import evaluate_clock_policy
from atlas.market_data.clock_authority.registry import ClockSourceRegistry
from atlas.market_data.clock_authority.supervisor import ClockAuthority

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def obs(
    source, group, offset=4.0, *, age=1, uncertainty=8.0, protocol="NTP", independence_verified=True
):
    return ClockObservation(
        source,
        protocol,
        group,
        (NOW - timedelta(seconds=age)).isoformat(),
        offset,
        10.0,
        uncertainty,
        stratum=2 if protocol == "NTP" else None,
        independence_verified=independence_verified,
    )


def test_registry_rejects_duplicate_ids_and_invalid_timeouts():
    source = ClockSource("x", "NTP", "pool.example", "g")
    with pytest.raises(ValueError, match="duplicate"):
        ClockSourceRegistry([source, source])
    with pytest.raises(ValueError):
        ClockSource("y", "NTP", "pool.example", "g", timeout_seconds=0)


def test_observation_rejects_naive_and_bad_uncertainty():
    with pytest.raises(ValueError, match="timezone-aware"):
        obs("a", "a").__class__("a", "NTP", "a", "2026-12-17T12:00:00", 0, 10, 5, stratum=2)
    with pytest.raises(ValueError, match="uncertainty"):
        ClockObservation("a", "NTP", "a", NOW.isoformat(), 0, 10, 1, stratum=2)


def test_consensus_requires_independent_groups_and_rejects_correlated_sources():
    result = build_consensus([obs("a", "same"), obs("b", "same", 5)], now=NOW)
    assert result["status"] == "NO_QUORUM"
    assert result["rejected_sources"][0]["reason"] == "CORRELATED_GROUP_DUPLICATE"


def test_consensus_uses_median_and_rejects_outlier():
    result = build_consensus(
        [
            obs("a", "a", 3),
            obs("b", "b", 4),
            obs("c", "c", 5),
            obs("d", "d", 900),
        ],
        now=NOW,
    )
    assert result["status"] == "CONSENSUS"
    assert result["offset_ms"] == 4
    assert "d" not in result["accepted_sources"]


def test_consensus_rejects_stale_and_future_observations():
    result = build_consensus([obs("old", "old", age=100), obs("future", "future", age=-1)], now=NOW)
    assert result["status"] == "NO_QUORUM"
    assert {row["reason"] for row in result["rejected_sources"]} == {
        "STALE_OBSERVATION",
        "FUTURE_OBSERVATION",
    }


def test_policy_is_fail_closed_and_never_authorizes_pit_or_execution():
    windows = {
        "synchronized": True,
        "source": "pool.ntp.org",
        "stratum": 2,
        "last_successful_sync_at": (NOW - timedelta(seconds=10)).isoformat(),
    }
    result = evaluate_clock_policy([obs("a", "a"), obs("b", "b", 5)], windows, now=NOW)
    assert result["status"] == "PASS_FOR_LOCAL_TIMESTAMPING"
    assert result["pit_certified"] is False
    assert result["pit_gate_passed"] is False
    assert result["execution_authorized"] is False
    assert result["live_trading_enabled"] is False


def test_policy_blocks_without_windows_sync_or_quorum():
    result = evaluate_clock_policy([], {"synchronized": False}, now=NOW)
    assert result["status"] == "BLOCKED"
    assert "WINDOWS_TIME_NOT_SYNCHRONIZED" in result["reasons"]
    assert "INDEPENDENT_CLOCK_QUORUM_MISSING" in result["reasons"]


def test_policy_respects_w32time_poll_interval_with_a_hard_maximum():
    windows = {
        "synchronized": True,
        "source": "pool.ntp.org",
        "stratum": 3,
        "poll_interval_seconds": 1024,
        "last_successful_sync_at": (NOW - timedelta(seconds=1200)).isoformat(),
    }
    result = evaluate_clock_policy([obs("a", "a"), obs("b", "b", 5)], windows, now=NOW)
    assert result["windows_sync_max_age_seconds"] == 1800
    assert "WINDOWS_TIME_SYNC_STALE" not in result["reasons"]
    assert result["status"] == "PASS_FOR_LOCAL_TIMESTAMPING"

    windows["last_successful_sync_at"] = (NOW - timedelta(seconds=1801)).isoformat()
    stale = evaluate_clock_policy([obs("a", "a"), obs("b", "b", 5)], windows, now=NOW)
    assert "WINDOWS_TIME_SYNC_STALE" in stale["reasons"]
    assert stale["status"] == "BLOCKED"


def test_policy_accepts_8192_second_w32time_poll_but_keeps_30m_cap():
    windows = {
        "synchronized": True,
        "source": "194.225.150.25",
        "stratum": 3,
        "poll_interval_seconds": 8192,
        "last_successful_sync_at": (NOW - timedelta(seconds=596)).isoformat(),
    }
    result = evaluate_clock_policy([obs("a", "a"), obs("b", "b", 5)], windows, now=NOW)
    assert result["windows_sync_max_age_seconds"] == 1800
    assert "WINDOWS_TIME_SYNC_STALE" not in result["reasons"]
    assert result["status"] == "PASS_FOR_LOCAL_TIMESTAMPING"


def test_extended_poll_interval_does_not_relax_clock_offset_gate():
    windows = {
        "synchronized": True,
        "source": "194.225.150.25",
        "stratum": 3,
        "poll_interval_seconds": 8192,
        "last_successful_sync_at": (NOW - timedelta(seconds=596)).isoformat(),
    }
    result = evaluate_clock_policy([obs("a", "a", 118.0), obs("b", "b", 119.0)], windows, now=NOW)
    assert result["windows_sync_max_age_seconds"] == 1800
    assert "WINDOWS_TIME_SYNC_STALE" not in result["reasons"]
    assert "CLOCK_OFFSET_OUT_OF_TOLERANCE" in result["reasons"]
    assert result["status"] == "BLOCKED"


def test_journal_is_hash_chained_append_only_and_detects_tampering(tmp_path):
    journal = ClockAuthorityJournal(tmp_path / "authority.sqlite3")
    event = {"type": "TEST", "recorded_at": NOW.isoformat()}
    assert journal.append(event) is True
    assert journal.append(event) is False
    assert journal.verify() == (True, 1, None)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        journal.db.execute("UPDATE clock_authority_events SET event_json='{}'")
    journal.db.execute("DROP TRIGGER clock_authority_no_update")
    journal.db.execute("UPDATE clock_authority_events SET event_json='{}'")
    journal.db.commit()
    assert journal.verify() == (False, 1, 1)
    journal.close()


def test_supervisor_isolates_failed_sources_and_journals_failures(tmp_path):
    sources = [
        ClockSource("one", "NTP", "one.example", "g1", "PRIMARY", independence_verified=True),
        ClockSource("two", "NTP", "two.example", "g2", "SECONDARY", independence_verified=True),
    ]
    registry = ClockSourceRegistry(sources)
    journal = ClockAuthorityJournal(tmp_path / "cycle.sqlite3")

    def good(source):
        return obs(source.source_id, source.independence_group)

    def bad(_source):
        raise TimeoutError()

    authority = ClockAuthority(registry, journal, {"one": bad, "two": good})
    result = authority.run_cycle({"synchronized": False}, now=NOW)
    assert result["observations"] == 1
    assert result["failures"] == [{"source_id": "one", "error": "TimeoutError"}]
    assert result["source_failover"] == {
        "status": "FALLBACK_OBSERVATIONS_ONLY",
        "primary_source_ids": ["one"],
        "primary_failures": ["one"],
        "fallback_observed_sources": ["two"],
        "fallback_accepted_sources": [],
        "timestamp_ingestion_allowed": False,
    }
    assert result["journal_integrity"]["valid"] is True
    assert journal.verify()[1] == 3
    journal.close()


def test_fallback_consensus_does_not_override_windows_sync_gate(tmp_path):
    sources = [
        ClockSource(
            "primary", "NTP", "primary.example", "primary", "PRIMARY", independence_verified=True
        ),
        ClockSource(
            "fallback-a",
            "NTP",
            "fallback-a.example",
            "fallback-a",
            "SECONDARY",
            independence_verified=True,
        ),
        ClockSource(
            "fallback-b",
            "NTP",
            "fallback-b.example",
            "fallback-b",
            "SECONDARY",
            independence_verified=True,
        ),
    ]
    registry = ClockSourceRegistry(sources)
    journal = ClockAuthorityJournal(tmp_path / "fallback.sqlite3")

    def probe(source):
        if source.source_id == "primary":
            raise TimeoutError()
        return obs(source.source_id, source.independence_group)

    authority = ClockAuthority(registry, journal, {source.source_id: probe for source in sources})
    report = authority.run_cycle({"synchronized": False}, now=NOW)
    assert report["source_failover"]["status"] == "FALLBACK_CONSENSUS"
    assert report["source_failover"]["fallback_accepted_sources"] == ["fallback-a", "fallback-b"]
    assert report["source_failover"]["timestamp_ingestion_allowed"] is False
    assert report["policy"]["status"] == "BLOCKED"
    assert "WINDOWS_TIME_NOT_SYNCHRONIZED" in report["policy"]["reasons"]
    journal.close()


def test_policy_requires_real_ntp_evidence_even_if_https_quorum_exists():
    from atlas.market_data.clock_authority.models import ClockObservation

    https = [
        ClockObservation(
            "h1", "HTTPS", "h1", NOW.isoformat(), 1, 10, 55, independence_verified=True
        ),
        ClockObservation(
            "h2", "EXCHANGE", "h2", NOW.isoformat(), 2, 10, 55, independence_verified=True
        ),
    ]
    windows = {
        "synchronized": True,
        "source": "pool.ntp.org",
        "stratum": 2,
        "last_successful_sync_at": (NOW - timedelta(seconds=10)).isoformat(),
    }
    result = evaluate_clock_policy(https, windows, now=NOW)
    assert "VALIDATED_NTP_EVIDENCE_MISSING" in result["reasons"]
    assert result["status"] == "BLOCKED"


def test_default_probe_registry_covers_all_registered_sources():
    from atlas.market_data.clock_authority.probes import build_default_probes

    registry = ClockSourceRegistry()
    probes = build_default_probes()
    assert set(probes) == {source.source_id for source in registry.enabled()}


def test_ntp_timestamp_conversion_round_trip():
    from atlas.market_data.clock_authority.ntp import _from_ntp, _to_ntp

    stamp = 1_797_523_200.125
    sec, fraction = _to_ntp(stamp)
    assert abs(_from_ntp(sec, fraction) - stamp) < 1e-6


def test_ntp_uncertainty_includes_root_dispersion_and_half_root_delay():
    import struct

    from atlas.market_data.clock_authority.ntp import _root_error_bound_ms

    response = bytearray(48)
    struct.pack_into("!i", response, 4, round(0.040 * 65536))
    struct.pack_into("!I", response, 8, round(0.060 * 65536))
    assert abs(_root_error_bound_ms(response) - 80.0) < 0.02


def test_ntp_negative_root_delay_does_not_reduce_uncertainty():
    import struct

    from atlas.market_data.clock_authority.ntp import _root_error_bound_ms

    response = bytearray(48)
    struct.pack_into("!i", response, 4, round(-0.040 * 65536))
    struct.pack_into("!I", response, 8, round(0.060 * 65536))
    assert abs(_root_error_bound_ms(response) - 60.0) < 0.02


def test_primary_ntp_batch_selects_tightest_bound_and_records_sample_spread(monkeypatch):
    from atlas.market_data.clock_authority import probes

    source = ClockSource(
        "primary",
        "NTP",
        "primary.example",
        "primary",
        "PRIMARY",
        independence_verified=True,
    )
    samples = iter(
        [
            obs("primary", "primary", 10.0, uncertainty=10.0),
            obs("primary", "primary", 12.0, uncertainty=8.0),
            obs("primary", "primary", 100.0, uncertainty=12.0),
        ]
    )
    monkeypatch.setattr(probes, "probe_ntp", lambda *args, **kwargs: next(samples))
    monkeypatch.setattr(probes.time, "sleep", lambda _seconds: None)

    result = probes._probe_ntp_batch(source)
    assert result.offset_ms == 12.0
    assert result.round_trip_ms == 10.0
    assert result.uncertainty_ms == 8.0
    assert result.sample_count == 3
    assert result.sample_spread_ms == 90.0


def test_primary_ntp_batch_requires_at_least_two_successful_samples(monkeypatch):
    from atlas.market_data.clock_authority import probes

    source = ClockSource(
        "primary",
        "NTP",
        "primary.example",
        "primary",
        "PRIMARY",
        independence_verified=True,
    )
    calls = iter([obs("primary", "primary"), TimeoutError(), TimeoutError()])

    def fake_probe(*args, **kwargs):
        item = next(calls)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(probes, "probe_ntp", fake_probe)
    monkeypatch.setattr(probes.time, "sleep", lambda _seconds: None)
    with pytest.raises(TimeoutError, match="NTP_SAMPLE_QUORUM_INSUFFICIENT"):
        probes._probe_ntp_batch(source)


def test_supervisor_evaluates_probe_freshness_at_cycle_completion(tmp_path):
    import time

    sources = [
        ClockSource("one", "NTP", "one.example", "g1", "PRIMARY", independence_verified=True),
        ClockSource("two", "NTP", "two.example", "g2", "SECONDARY", independence_verified=True),
    ]
    registry = ClockSourceRegistry(sources)
    journal = ClockAuthorityJournal(tmp_path / "probe-completion.sqlite3")

    def live_probe(source):
        time.sleep(0.05)
        return ClockObservation(
            source.source_id,
            "NTP",
            source.independence_group,
            datetime.now(UTC).isoformat(),
            3.0,
            10.0,
            8.0,
            stratum=2,
            independence_verified=True,
        )

    authority = ClockAuthority(
        registry, journal, {source.source_id: live_probe for source in sources}
    )
    result = authority.run_cycle({"synchronized": False})
    rejected = result["policy"]["consensus"]["rejected_sources"]
    assert all(item["reason"] != "FUTURE_OBSERVATION" for item in rejected)
    assert result["policy"]["consensus"]["independent_groups"] == 2
    assert result["policy"]["status"] == "BLOCKED"
    assert "WINDOWS_TIME_NOT_SYNCHRONIZED" in result["policy"]["reasons"]
    assert journal.verify()[0] is True
    journal.close()


def test_high_windows_root_dispersion_is_advisory_when_independent_ntp_quorum_is_healthy():
    windows = {
        "synchronized": True,
        "source": "194.225.150.25,0x8",
        "stratum": 3,
        "last_successful_sync_at": (NOW - timedelta(seconds=5)).isoformat(),
        "root_delay_seconds": 0.112,
        "root_dispersion_seconds": 8.27,
    }
    result = evaluate_clock_policy([obs("a", "a"), obs("b", "b", 5)], windows, now=NOW)
    assert "WINDOWS_ROOT_DISPERSION_TOO_HIGH" not in result["reasons"]
    assert "WINDOWS_ROOT_DISPERSION_ADVISORY_HIGH" in result["warnings"]
    assert result["windows_root_dispersion_seconds"] == 8.27
    assert result["status"] == "PASS_FOR_LOCAL_TIMESTAMPING"
    assert result["timestamp_ingestion_allowed"] is True
    assert result["pit_certified"] is False
    assert result["execution_authorized"] is False


def test_policy_blocks_excessive_repeated_ntp_sample_spread():
    from dataclasses import replace

    windows = {
        "synchronized": True,
        "source": "194.225.150.25,0x8",
        "stratum": 3,
        "last_successful_sync_at": (NOW - timedelta(seconds=5)).isoformat(),
    }
    observations = [
        replace(obs("a", "a"), sample_count=3, sample_spread_ms=125.0),
        obs("b", "b", 5),
    ]
    result = evaluate_clock_policy(observations, windows, now=NOW)
    assert "NTP_SAMPLE_SPREAD_TOO_HIGH" in result["reasons"]
    assert result["status"] == "BLOCKED"


def test_invalid_windows_root_dispersion_still_blocks():
    windows = {
        "synchronized": True,
        "source": "194.225.150.25,0x8",
        "stratum": 3,
        "last_successful_sync_at": (NOW - timedelta(seconds=5)).isoformat(),
        "root_dispersion_seconds": "invalid",
    }
    result = evaluate_clock_policy([obs("a", "a"), obs("b", "b", 5)], windows, now=NOW)
    assert "WINDOWS_ROOT_DISPERSION_INVALID" in result["reasons"]
    assert result["status"] == "BLOCKED"


def test_policy_honors_w32time_4096_second_poll_with_strict_1800_second_cap():
    windows = {
        "synchronized": True,
        "source": "194.225.150.25,0x8",
        "stratum": 3,
        "poll_interval_seconds": 4096,
        "last_successful_sync_at": (NOW - timedelta(seconds=840)).isoformat(),
        "root_delay_seconds": 0.105,
        "root_dispersion_seconds": 0.139,
    }
    result = evaluate_clock_policy(
        [obs("a", "a", 89.0, uncertainty=83.0), obs("b", "b", 90.0, uncertainty=61.0)],
        windows,
        now=NOW,
    )
    assert result["windows_sync_max_age_seconds"] == 1800
    assert "WINDOWS_TIME_SYNC_STALE" not in result["reasons"]
    assert result["timestamp_ingestion_allowed"] is True

    windows["last_successful_sync_at"] = (NOW - timedelta(seconds=1801)).isoformat()
    stale = evaluate_clock_policy(
        [obs("a", "a", 89.0, uncertainty=83.0), obs("b", "b", 90.0, uncertainty=61.0)],
        windows,
        now=NOW,
    )
    assert stale["windows_sync_max_age_seconds"] == 1800
    assert "WINDOWS_TIME_SYNC_STALE" in stale["reasons"]
    assert stale["timestamp_ingestion_allowed"] is False


def test_observation_supports_separate_received_and_available_timestamps():
    received = NOW.isoformat()
    available = (NOW + timedelta(milliseconds=3)).isoformat()
    item = ClockObservation(
        "clock-a",
        "NTP",
        "group-a",
        (NOW - timedelta(milliseconds=5)).isoformat(),
        2.0,
        10.0,
        8.0,
        received_at=received,
        available_at=available,
        stratum=2,
    )
    record = item.as_record()
    assert record["observed_at"] == (NOW - timedelta(milliseconds=5)).isoformat()
    assert record["received_at"] == received
    assert record["available_at"] == available


def test_observation_rejects_naive_received_or_available_timestamp():
    base = dict(
        source_id="clock-a",
        protocol="NTP",
        independence_group="group-a",
        observed_at=NOW.isoformat(),
        offset_ms=2.0,
        round_trip_ms=10.0,
        uncertainty_ms=8.0,
        stratum=2,
    )
    with pytest.raises(ValueError, match="received_at must be timezone-aware"):
        ClockObservation(**base, received_at="2026-12-17T12:00:00")
    with pytest.raises(ValueError, match="available_at must be timezone-aware"):
        ClockObservation(**base, available_at="2026-12-17T12:00:00")


def test_supervisor_stamps_received_and_available_without_changing_observed_at(tmp_path):
    source = ClockSource("one", "NTP", "one.example", "g1", "PRIMARY", independence_verified=True)
    registry = ClockSourceRegistry([source])
    journal = ClockAuthorityJournal(tmp_path / "timestamps.sqlite3")
    original = obs("one", "g1", age=2)
    authority = ClockAuthority(registry, journal, {"one": lambda _source: original})
    report = authority.run_cycle({"synchronized": False}, now=NOW)
    stored = journal.db.execute(
        "SELECT event_json FROM clock_authority_events WHERE event_json LIKE '%OBSERVATION%'"
    ).fetchone()
    event = json.loads(stored[0])
    assert event["observed_at"] == original.as_record()["observed_at"]
    assert event["received_at"] == NOW.isoformat()
    assert event["available_at"] == NOW.isoformat()
    assert report["observations"] == 1
    journal.close()
