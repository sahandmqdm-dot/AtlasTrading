from __future__ import annotations

import hashlib
import json
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True, slots=True)
class ClockSample:
    utc: str
    monotonic_ns: int
    source: str
    trusted: bool
    evidence_id: str
    evidence: dict


class ClockAuthority:
    """Fail-closed clock authority backed by asynchronous Chrony evidence.

    Chrony is sampled on a daemon thread and cached briefly. Market-event
    creation never waits for subprocess I/O or blocks the collector event loop.
    While the first sample is pending, the returned evidence is untrusted and
    therefore cannot authorize PIT eligibility.
    """

    _cache_lock = threading.Lock()
    _cache_checked_at = 0.0
    _cache_evidence: dict | None = None
    _cache_evidence_id: str | None = None
    _refreshing = False
    _cache_ttl_seconds = 30.0

    @staticmethod
    def normalize_epoch_ms(value):
        try:
            n = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_exchange_timestamp") from exc
        if n <= 0 or n > 9999999999999:
            raise ValueError("exchange_timestamp_out_of_range")
        return n

    @staticmethod
    def _canonical_evidence(evidence):
        canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def _fallback_evidence(cls):
        evidence = {
            "schema": "atlas.clock-authority.evidence.v1",
            "captured_at_utc": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "clock_source": "system_clock",
            "trusted": False,
            "stratum": None,
            "leap_status": None,
            "reference_id": None,
            "system_time": None,
            "last_offset": None,
            "rms_offset": None,
            "root_delay": None,
            "root_dispersion": None,
            "selected_source": None,
            "tracking_output_sha256": None,
            "sources_output_sha256": None,
            "tracking_error": "chrony_sample_pending_or_unavailable",
            "sources_error": "chrony_sample_pending_or_unavailable",
        }
        return evidence, cls._canonical_evidence(evidence)

    @staticmethod
    def _run_chrony(args):
        try:
            result = subprocess.run(
                ["chronyc", *args],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return None, f"{type(exc).__name__}:{exc}"
        if result.returncode != 0:
            return None, f"chronyc_exit_{result.returncode}:{result.stderr.strip()[:300]}"
        return result.stdout.strip(), None

    @classmethod
    def _refresh_evidence(cls):
        tracking, tracking_error = cls._run_chrony(["tracking"])
        sources, sources_error = cls._run_chrony(["-n", "sources"])
        fields = {}
        if tracking:
            for line in tracking.splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    fields[key.strip()] = value.strip()
        try:
            stratum = int(fields.get("Stratum", "0").split()[0])
        except (ValueError, IndexError):
            stratum = 0
        selected_source = next(
            (
                line.strip()
                for line in (sources or "").splitlines()
                if line.lstrip().startswith("^*")
            ),
            None,
        )
        trusted = bool(
            tracking
            and sources
            and stratum > 0
            and fields.get("Leap status") == "Normal"
            and selected_source
        )
        evidence = {
            "schema": "atlas.clock-authority.evidence.v1",
            "captured_at_utc": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "clock_source": "chrony" if trusted else "system_clock",
            "trusted": trusted,
            "stratum": stratum or None,
            "leap_status": fields.get("Leap status"),
            "reference_id": fields.get("Reference ID"),
            "system_time": fields.get("System time"),
            "last_offset": fields.get("Last offset"),
            "rms_offset": fields.get("RMS offset"),
            "root_delay": fields.get("Root delay"),
            "root_dispersion": fields.get("Root dispersion"),
            "selected_source": selected_source,
            "tracking_output_sha256": hashlib.sha256(tracking.encode("utf-8")).hexdigest()
            if tracking
            else None,
            "sources_output_sha256": hashlib.sha256(sources.encode("utf-8")).hexdigest()
            if sources
            else None,
            "tracking_error": tracking_error,
            "sources_error": sources_error,
        }
        return evidence, cls._canonical_evidence(evidence)

    @classmethod
    def _refresh_cache(cls):
        try:
            evidence, evidence_id = cls._refresh_evidence()
        except Exception as exc:  # noqa: BLE001 - any probe failure must fail closed.
            evidence, _ = cls._fallback_evidence()
            evidence["tracking_error"] = f"{type(exc).__name__}:{exc}"
            evidence_id = cls._canonical_evidence(evidence)
        with cls._cache_lock:
            cls._cache_evidence = evidence
            cls._cache_evidence_id = evidence_id
            cls._cache_checked_at = time.monotonic()
            cls._refreshing = False

    def sample(self):
        now_monotonic = time.monotonic()
        cls = type(self)
        with cls._cache_lock:
            stale = (
                cls._cache_evidence is None
                or now_monotonic - cls._cache_checked_at >= cls._cache_ttl_seconds
            )
            if stale and not cls._refreshing:
                cls._refreshing = True
                threading.Thread(
                    target=cls._refresh_cache,
                    name="atlas-clock-authority",
                    daemon=True,
                ).start()
            if cls._cache_evidence is None:
                evidence, evidence_id = cls._fallback_evidence()
            else:
                evidence = dict(cls._cache_evidence)
                evidence_id = cls._cache_evidence_id

        return ClockSample(
            utc=datetime.now(UTC).isoformat(timespec="milliseconds"),
            monotonic_ns=time.monotonic_ns(),
            source=evidence["clock_source"],
            trusted=bool(evidence["trusted"]),
            evidence_id=evidence_id,
            evidence=evidence,
        )
