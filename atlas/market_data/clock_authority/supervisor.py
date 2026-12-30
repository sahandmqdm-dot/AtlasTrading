"""Failure-isolated probe orchestration and auditable authority snapshots."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from .journal import ClockAuthorityJournal
from .models import ClockObservation
from .policy import evaluate_clock_policy


class ClockAuthority:
    def __init__(self, registry, journal: ClockAuthorityJournal, probes):
        self.registry = registry
        self.journal = journal
        self.probes = probes

    def run_cycle(self, windows_time, *, now=None):
        cycle_started_at = now or datetime.now(UTC)
        observations, failures = [], []
        for source in self.registry.enabled():
            probe = self.probes.get(source.source_id)
            if probe is None:
                failures.append({"source_id": source.source_id, "error": "PROBE_NOT_CONFIGURED"})
                continue
            try:
                observation = probe(source)
                received_at = now or datetime.now(UTC)
                if not isinstance(observation, ClockObservation):
                    raise TypeError("probe did not return ClockObservation")
                if (
                    observation.source_id != source.source_id
                    or observation.protocol != source.protocol
                    or observation.independence_group != source.independence_group
                    or observation.independence_verified != source.independence_verified
                ):
                    raise ValueError("probe metadata does not match registered source")
                observation = replace(
                    observation,
                    received_at=received_at.isoformat(),
                    available_at=(now or datetime.now(UTC)).isoformat(),
                )
                observations.append(observation)
                self.journal.append({"type": "OBSERVATION", **observation.as_record()})
            except Exception as exc:
                failure = {"source_id": source.source_id, "error": type(exc).__name__}
                failures.append(failure)
                self.journal.append(
                    {
                        "type": "SOURCE_FAILURE",
                        **failure,
                        "recorded_at": cycle_started_at.isoformat(),
                    }
                )
        # Probes are sequential and can take several seconds. Evaluate freshness
        # against cycle completion time, not the timestamp captured before probes.
        policy_now = now if now is not None else datetime.now(UTC)
        policy = evaluate_clock_policy(observations, windows_time, now=policy_now)
        source_by_id = {source.source_id: source for source in self.registry.enabled()}
        primary_ids = {
            source.source_id
            for source in self.registry.enabled()
            if source.trust_class == "PRIMARY"
        }
        primary_failures = [
            item["source_id"] for item in failures if item["source_id"] in primary_ids
        ]
        observed_ids = {item.source_id for item in observations}
        fallback_observed = sorted(
            source_id
            for source_id in observed_ids
            if source_id in source_by_id and source_by_id[source_id].trust_class != "PRIMARY"
        )
        consensus = policy.get("consensus", {})
        accepted_ids = set(consensus.get("accepted_sources", []))
        fallback_accepted = (
            sorted(set(fallback_observed) & accepted_ids)
            if consensus.get("status") == "CONSENSUS"
            else []
        )
        if not primary_ids:
            fallback_status = "NO_PRIMARY_CONFIGURED"
        elif not primary_failures:
            fallback_status = "PRIMARY_SOURCES_RESPONDING"
        elif fallback_accepted:
            fallback_status = "FALLBACK_CONSENSUS"
        elif fallback_observed:
            fallback_status = "FALLBACK_OBSERVATIONS_ONLY"
        else:
            fallback_status = "FALLBACK_UNAVAILABLE"
        source_failover = {
            "status": fallback_status,
            "primary_source_ids": sorted(primary_ids),
            "primary_failures": sorted(primary_failures),
            "fallback_observed_sources": fallback_observed,
            "fallback_accepted_sources": fallback_accepted,
            "timestamp_ingestion_allowed": policy["timestamp_ingestion_allowed"],
        }
        report = {
            "type": "AUTHORITY_CYCLE",
            "recorded_at": policy_now.isoformat(),
            "observations": len(observations),
            "failures": failures,
            "source_failover": source_failover,
            "policy": policy,
        }
        self.journal.append(report)
        valid, count, broken = self.journal.verify()
        report["journal_integrity"] = {"valid": valid, "records": count, "broken_sequence": broken}
        if not valid:
            report["policy"]["status"] = "BLOCKED"
            report["policy"]["timestamp_ingestion_allowed"] = False
            report["source_failover"]["timestamp_ingestion_allowed"] = False
            report["policy"]["reasons"].append("CLOCK_JOURNAL_INTEGRITY_FAILURE")
        return report
