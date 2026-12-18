"""Minimal validated NTPv4 client. Measures only; never changes the operating-system clock."""
from __future__ import annotations

import socket
import struct
import time
from datetime import UTC, datetime

from .models import ClockObservation

_NTP_EPOCH = 2_208_988_800


def _to_ntp(unix_seconds: float) -> tuple[int, int]:
    value = unix_seconds + _NTP_EPOCH
    seconds = int(value)
    fraction = int((value - seconds) * (1 << 32))
    return seconds & 0xFFFFFFFF, fraction & 0xFFFFFFFF


def _from_ntp(seconds: int, fraction: int) -> float:
    return seconds - _NTP_EPOCH + fraction / float(1 << 32)


def _root_error_bound_ms(response: bytes) -> float:
    """Return NTP root-distance contribution to the clock uncertainty bound."""
    if len(response) < 12:
        raise ValueError("NTP response is too short for root metrics")
    root_delay_ms = struct.unpack_from("!i", response, 4)[0] / 65536.0 * 1000.0
    root_dispersion_ms = struct.unpack_from("!I", response, 8)[0] / 65536.0 * 1000.0
    return root_dispersion_ms + max(0.0, root_delay_ms) / 2.0


def probe_ntp(host: str, *, timeout_seconds: float = 2.0,
              independence_group: str | None = None,
              source_id: str | None = None,
              independence_verified: bool = False) -> ClockObservation:
    if not host or timeout_seconds <= 0:
        raise ValueError("host and positive timeout are required")
    packet = bytearray(48)
    packet[0] = (4 << 3) | 3
    wall_t1 = time.time()
    mono_t1 = time.monotonic()
    sec, frac = _to_ntp(wall_t1)
    struct.pack_into("!II", packet, 40, sec, frac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout_seconds)
        sock.sendto(packet, (host, 123))
        response, _ = sock.recvfrom(512)
    mono_t4 = time.monotonic()
    wall_t4 = time.time()
    if abs((wall_t4 - wall_t1) - (mono_t4 - mono_t1)) > 0.050:
        raise ValueError("LOCAL_WALL_CLOCK_STEP_DURING_NTP_PROBE")
    if len(response) < 48:
        raise ValueError("NTP response shorter than 48 bytes")
    li_vn_mode = response[0]
    leap, version, mode = li_vn_mode >> 6, (li_vn_mode >> 3) & 7, li_vn_mode & 7
    stratum = response[1]
    if leap == 3 or version not in (3, 4) or mode != 4:
        raise ValueError("invalid NTP leap/version/mode")
    if stratum == 0:
        raise ValueError("NTP Kiss-o'-Death response")
    if not 1 <= stratum <= 15:
        raise ValueError("invalid NTP stratum")
    if struct.unpack_from("!II", response, 24) != (sec, frac):
        raise ValueError("NTP originate timestamp mismatch")
    t2 = _from_ntp(*struct.unpack_from("!II", response, 32))
    t3 = _from_ntp(*struct.unpack_from("!II", response, 40))
    elapsed = mono_t4 - mono_t1
    t4 = wall_t1 + elapsed
    delay = elapsed - (t3 - t2)
    if delay < -0.005 or delay > timeout_seconds * 2:
        raise ValueError("implausible NTP delay")
    delay = max(0.0, delay)
    offset = ((t2 - wall_t1) + (t3 - t4)) / 2.0
    return ClockObservation(
        source_id=source_id or f"ntp:{host}", protocol="NTP",
        independence_group=independence_group or host,
        observed_at=datetime.fromtimestamp(wall_t4, UTC).isoformat(),
        offset_ms=offset * 1000.0, round_trip_ms=delay * 1000.0,
        uncertainty_ms=delay * 500.0 + _root_error_bound_ms(response) + 2.0,
        stratum=stratum,
        independence_verified=independence_verified,
    )
