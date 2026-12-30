"""Fail-closed time policy. Clock health never grants PIT or order permissions."""

from __future__ import annotations

from datetime import UTC, datetime

from .consensus import build_consensus


def evaluate_clock_policy(observations, windows_time, *, now=None) -> dict:
    current = now or datetime.now(UTC)
    reasons = []
    warnings = []
    root_dispersion_value = None
    if windows_time.get("synchronized") is not True:
        reasons.append("WINDOWS_TIME_NOT_SYNCHRONIZED")
    source = str(windows_time.get("source") or "").lower()
    if not source or "local cmos" in source or source in {"unknown", "unspecified"}:
        reasons.append("WINDOWS_TIME_SOURCE_UNTRUSTED")
    try:
        stratum = int(windows_time.get("stratum"))
    except (TypeError, ValueError):
        stratum = 0
    if not 1 <= stratum <= 15:
        reasons.append("WINDOWS_TIME_STRATUM_INVALID")
    # Windows root delay remains a hard gate. Root dispersion is retained as
    # a diagnostic warning: it is W32Time's path-specific error estimator and
    # can disagree with fresh end-to-end measurements of this host against
    # independent NTP sources. The independent quorum below remains mandatory
    # and enforces its own offset and uncertainty limits.
    try:
        root_delay = windows_time.get("root_delay_seconds")
        if root_delay is not None and (float(root_delay) < 0 or float(root_delay) > 0.500):
            reasons.append("WINDOWS_ROOT_DELAY_TOO_HIGH")
    except (TypeError, ValueError):
        reasons.append("WINDOWS_ROOT_DELAY_INVALID")
    try:
        root_dispersion = windows_time.get("root_dispersion_seconds")
        if root_dispersion is not None:
            value = float(root_dispersion)
            root_dispersion_value = value
            if value < 0:
                reasons.append("WINDOWS_ROOT_DISPERSION_INVALID")
            elif value > 1.000:
                warnings.append("WINDOWS_ROOT_DISPERSION_ADVISORY_HIGH")
    except (TypeError, ValueError):
        reasons.append("WINDOWS_ROOT_DISPERSION_INVALID")
    maximum_sync_age_seconds = 300
    try:
        poll_interval = float(windows_time.get("poll_interval_seconds") or 0)
        # W32Time reports exponential intervals; some hosts report 8192 seconds.
        # Accept plausible reported values, while the effective freshness window
        # remains hard-capped at 1800 seconds regardless of the host setting.
        if 0 < poll_interval <= 86400:
            maximum_sync_age_seconds = min(1800, max(300, poll_interval * 2))
    except (TypeError, ValueError):
        pass
    try:
        last_sync = datetime.fromisoformat(
            str(windows_time["last_successful_sync_at"]).replace("Z", "+00:00")
        )
        if last_sync.tzinfo is None or last_sync.utcoffset() is None:
            raise ValueError
        sync_age = (current.astimezone(UTC) - last_sync.astimezone(UTC)).total_seconds()
        if not 0 <= sync_age <= maximum_sync_age_seconds:
            reasons.append("WINDOWS_TIME_SYNC_STALE")
    except (KeyError, TypeError, ValueError):
        sync_age = None
        reasons.append("WINDOWS_TIME_LAST_SYNC_MISSING")

    consensus = build_consensus(observations, now=current)
    if consensus["status"] != "CONSENSUS":
        reasons.append("INDEPENDENT_CLOCK_QUORUM_MISSING")
    else:
        accepted = [
            item for item in observations if item.source_id in consensus["accepted_sources"]
        ]
        if not any(
            item.protocol == "NTP" and item.stratum is not None and 1 <= item.stratum <= 4
            for item in accepted
        ):
            reasons.append("VALIDATED_NTP_EVIDENCE_MISSING")
        if abs(consensus["offset_ms"]) > 100:
            reasons.append("CLOCK_OFFSET_OUT_OF_TOLERANCE")
        if consensus["uncertainty_ms"] > 100:
            reasons.append("CLOCK_UNCERTAINTY_TOO_HIGH")
        repeated_samples = [item for item in accepted if getattr(item, "sample_count", 1) > 1]
        if (
            repeated_samples
            and max(getattr(item, "sample_spread_ms", 0.0) for item in repeated_samples) > 100
        ):
            reasons.append("NTP_SAMPLE_SPREAD_TOO_HIGH")
    passed = not reasons
    return {
        "schema": "atlas.clock-authority.policy.v1",
        "status": "PASS_FOR_LOCAL_TIMESTAMPING" if passed else "BLOCKED",
        "timestamp_ingestion_allowed": passed,
        "reasons": list(dict.fromkeys(reasons)),
        "warnings": list(dict.fromkeys(warnings)),
        "windows_root_dispersion_seconds": (
            round(root_dispersion_value, 6)
            if root_dispersion_value is not None and root_dispersion_value >= 0
            else None
        ),
        "consensus": consensus,
        "windows_sync_age_seconds": round(sync_age, 3) if sync_age is not None else None,
        "windows_sync_max_age_seconds": round(maximum_sync_age_seconds, 3),
        "pit_certified": False,
        "pit_gate_passed": False,
        "execution_authorized": False,
        "live_trading_enabled": False,
    }
