"""Diagnostic HTTPS time observations; never adjusts the host clock or certifies PIT."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from time import monotonic
from urllib.error import URLError
from urllib.request import Request, urlopen

from atlas.market_data.clock_health_store import ClockHealthSample

_DEFAULT_ENDPOINT = "https://timeapi.io/api/Time/current/zone?timeZone=UTC"
_PROVIDER = "timeapi_io"


def collect_https_clock_sample(
    *,
    timeout_seconds: float = 5.0,
    max_round_trip_ms: float = 1000.0,
    endpoint: str = _DEFAULT_ENDPOINT,
) -> ClockHealthSample:
    """Fetch UTC JSON time and record a conservative diagnostic offset estimate.

    The provider's timezone-naive ``dateTime`` is interpreted as UTC only after
    validating ``timeZone == 'UTC'``. Uncertainty includes RTT/2 plus a 50 ms
    allowance for timestamp resolution/provider processing. It is still only a
    lower-bound diagnostic estimate: network asymmetry and provider integrity
    cannot be established by HTTPS alone.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if max_round_trip_ms <= 0:
        raise ValueError("max_round_trip_ms must be positive")
    if not endpoint.startswith("https://"):
        raise ValueError("clock endpoint must use HTTPS")

    request = Request(
        endpoint,
        headers={"Accept": "application/json", "User-Agent": "AtlasClockMonitor/1.0"},
    )
    local_start = datetime.now(UTC)
    monotonic_start = monotonic()
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("clock response exceeds 64 KiB")
            payload = json.loads(raw.decode("utf-8"))
    except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"HTTPS clock provider request failed: {type(exc).__name__}") from exc
    monotonic_end = monotonic()
    local_end = datetime.now(UTC)

    if not isinstance(payload, dict) or payload.get("timeZone") != "UTC":
        raise ValueError("clock provider did not return the requested UTC timezone")
    try:
        provider_naive = datetime.fromisoformat(str(payload["dateTime"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("clock provider returned an invalid dateTime") from exc
    if provider_naive.tzinfo is not None:
        raise ValueError("expected timezone-naive dateTime with explicit UTC timeZone field")
    provider_time = provider_naive.replace(tzinfo=UTC)

    round_trip_ms = max(0.0, (monotonic_end - monotonic_start) * 1000.0)
    local_midpoint = local_start + timedelta(milliseconds=round_trip_ms / 2.0)
    offset_ms = (provider_time - local_midpoint).total_seconds() * 1000.0
    uncertainty_ms = round_trip_ms / 2.0 + 50.0
    return ClockHealthSample(
        provider=_PROVIDER,
        status="MEASURED" if round_trip_ms <= max_round_trip_ms else "HIGH_RTT",
        provider_time=provider_time.isoformat(),
        local_midpoint=local_midpoint.isoformat(),
        offset_ms=f"{offset_ms:.3f}",
        round_trip_ms=f"{round_trip_ms:.3f}",
        uncertainty_ms=f"{uncertainty_ms:.3f}",
        recorded_at=local_end.isoformat(),
    )


def summarize_https_clock_samples(samples: list[ClockHealthSample]) -> dict[str, object]:
    """Summarize HTTPS observations as diagnostics, always fail-closed for PIT."""
    if not samples:
        return {
            "status": "UNKNOWN",
            "provider": _PROVIDER,
            "sample_count": 0,
            "offset_median_ms": None,
            "uncertainty_max_ms": None,
            "pit_certified": False,
            "pit_gate_passed": False,
            "execution_authorized": False,
        }
    offsets = sorted(float(sample.offset_ms) for sample in samples)
    uncertainties = [float(sample.uncertainty_ms) for sample in samples]
    middle = len(offsets) // 2
    median_offset = (
        offsets[middle]
        if len(offsets) % 2
        else (offsets[middle - 1] + offsets[middle]) / 2.0
    )
    return {
        "status": "DIAGNOSTIC_ONLY",
        "provider": _PROVIDER,
        "sample_count": len(samples),
        "offset_median_ms": round(median_offset, 3),
        "uncertainty_max_ms": round(max(uncertainties), 3),
        "pit_certified": False,
        "pit_gate_passed": False,
        "execution_authorized": False,
    }
