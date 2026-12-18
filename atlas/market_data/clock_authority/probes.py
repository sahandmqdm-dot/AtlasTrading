"""Network adapters for the Clock Authority. No adapter changes host time."""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from urllib.request import ProxyHandler, Request, build_opener

from .models import ClockObservation, ClockSource
from .ntp import probe_ntp


def _https_json_time(source, *, timeout_seconds=None, proxy_url=None):
    timeout = timeout_seconds or source.timeout_seconds
    handlers = [ProxyHandler({"https": proxy_url, "http": proxy_url})] if proxy_url else []
    opener = build_opener(*handlers)
    request = Request(source.endpoint, headers={
        "Accept": "application/json", "User-Agent": "AtlasClockAuthority/1.0"
    })
    wall_start, mono_start = datetime.now(UTC), time.monotonic()
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP_STATUS_{response.status}")
        raw = response.read(65537)
    mono_end, wall_end = time.monotonic(), datetime.now(UTC)
    if len(raw) > 65536:
        raise ValueError("clock response exceeds 64 KiB")
    if abs((wall_end - wall_start).total_seconds() - (mono_end - mono_start)) > 0.050:
        raise ValueError("LOCAL_WALL_CLOCK_STEP_DURING_PROBE")
    payload = json.loads(raw.decode("utf-8"))
    if source.source_id == "exchange_okx":
        rows = payload.get("data")
        if payload.get("code") != "0" or not isinstance(rows, list) or not rows:
            raise ValueError("INVALID_OKX_TIME_PAYLOAD")
        provider_time = datetime.fromtimestamp(int(rows[0]["ts"]) / 1000, UTC)
        resolution_ms = 2.0
    else:
        if payload.get("timeZone") != "UTC":
            raise ValueError("PROVIDER_TIMEZONE_NOT_UTC")
        value = datetime.fromisoformat(str(payload["dateTime"]))
        if value.tzinfo is not None:
            raise ValueError("EXPECTED_TIMEZONE_NAIVE_UTC_VALUE")
        provider_time = value.replace(tzinfo=UTC)
        resolution_ms = 50.0
    rtt_ms = (mono_end - mono_start) * 1000
    midpoint = wall_start + timedelta(milliseconds=rtt_ms / 2)
    return ClockObservation(
        source_id=source.source_id, protocol=source.protocol,
        independence_group=source.independence_group, observed_at=wall_end.isoformat(),
        offset_ms=(provider_time - midpoint).total_seconds() * 1000,
        round_trip_ms=rtt_ms, uncertainty_ms=rtt_ms / 2 + resolution_ms,
        independence_verified=source.independence_verified,
    )


def _probe_ntp_batch(source: ClockSource, *, attempts: int = 3) -> ClockObservation:
    """Aggregate repeated primary NTP samples without understating uncertainty."""
    samples = []
    failures = []
    for index in range(attempts):
        try:
            samples.append(
                probe_ntp(
                    source.endpoint,
                    timeout_seconds=source.timeout_seconds,
                    independence_group=source.independence_group,
                    source_id=source.source_id,
                    independence_verified=source.independence_verified,
                )
            )
        except Exception as exc:
            failures.append(type(exc).__name__)
        if index + 1 < attempts:
            time.sleep(0.05)

    # Require at least two measurements; a single lucky packet is not a batch.
    if len(samples) < 2:
        raise TimeoutError(
            f"NTP_SAMPLE_QUORUM_INSUFFICIENT:{len(samples)}/{attempts}:"
            f"{','.join(failures)}"
        )

    # Select the tightest individually bounded observation. Each NTP sample
    # already includes RTT/2, server root distance and a local precision margin;
    # taking the minimum does not shrink that sample's stated error bound.
    selected = min(samples, key=lambda item: (item.uncertainty_ms, item.round_trip_ms))
    sample_offsets = [item.offset_ms for item in samples]
    return ClockObservation(
        source_id=source.source_id,
        protocol="NTP",
        independence_group=source.independence_group,
        observed_at=selected.observed_at,
        offset_ms=selected.offset_ms,
        round_trip_ms=selected.round_trip_ms,
        uncertainty_ms=selected.uncertainty_ms,
        stratum=selected.stratum,
        independence_verified=source.independence_verified,
        sample_count=len(samples),
        sample_spread_ms=max(sample_offsets) - min(sample_offsets),
    )


def build_default_probes(*, proxy_url=None):
    """Return isolated source adapters; callers decide whether a proxy is appropriate."""
    def make_probe(source):
        if source.protocol == "NTP":
            if source.trust_class == "PRIMARY":
                return _probe_ntp_batch(source)
            return probe_ntp(source.endpoint, timeout_seconds=source.timeout_seconds,
                             independence_group=source.independence_group,
                             source_id=source.source_id,
                             independence_verified=source.independence_verified)
        return _https_json_time(source, proxy_url=proxy_url)
    return {source_id: (lambda source: make_probe(source))
            for source_id in (
                "ntp_ir_ipm_as6736", "ntp_hostiran_as59441",
                "ntp_ptb_1", "ntp_cloudflare", "ntp_pool_eu",
                "ntp_pool_ir", "ntp_pool_asia",
                "https_timeapi", "exchange_okx"
            )}
