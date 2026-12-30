"""Explicit clock-source registry with auditable network-independence groups.

Independent NTP endpoints have origin ASNs checked through public
Team Cymru ASN-origin DNS:
- 194.225.150.25 -> AS6736 (IPM)
- time.cloudflare.com -> 162.159.200.123 -> AS13335 (Cloudflare)
- 62.60.129.188 -> AS59441 (HostIran)
The distinct origin ASNs support network-level independence. They do not prove
geographic or upstream-path independence, which remains a documented limitation.
"""

from __future__ import annotations

from .models import ClockSource

DEFAULT_SOURCES = (
    ClockSource(
        "ntp_ir_ipm_as6736",
        "NTP",
        "194.225.150.25",
        "asn_6736_ipm",
        "PRIMARY",
        independence_verified=True,
    ),
    ClockSource(
        "ntp_hostiran_as59441",
        "NTP",
        "62.60.129.188",
        "asn_59441_hostiran",
        "PRIMARY",
        independence_verified=True,
    ),
    # Additional sources remain unverified until their operator and routing
    # independence are established; observations from them cannot form quorum.
    ClockSource("ntp_ptb_1", "NTP", "ptbtime1.ptb.de", "ptb_ntp_pool", "SECONDARY"),
    ClockSource(
        "ntp_cloudflare",
        "NTP",
        "time.cloudflare.com",
        "asn_13335_cloudflare",
        "PRIMARY",
        independence_verified=True,
    ),
    ClockSource("ntp_pool_eu", "NTP", "0.europe.pool.ntp.org", "ntp_pool", "SECONDARY"),
    # NTP Pool DNS is dynamic; keep candidates unverified and correlated as one group.
    ClockSource("ntp_pool_ir", "NTP", "ir.pool.ntp.org", "ntp_pool_unverified", "SECONDARY"),
    ClockSource("ntp_pool_asia", "NTP", "0.asia.pool.ntp.org", "ntp_pool_unverified", "SECONDARY"),
    ClockSource(
        "https_timeapi",
        "HTTPS",
        "https://timeapi.io/api/Time/current/zone?timeZone=UTC",
        "timeapi_io",
        "TERTIARY",
    ),
    ClockSource(
        "exchange_okx", "EXCHANGE", "https://www.okx.com/api/v5/public/time", "okx", "TERTIARY"
    ),
)


class ClockSourceRegistry:
    def __init__(self, sources=DEFAULT_SOURCES):
        self._sources = {}
        for source in sources:
            if source.source_id in self._sources:
                raise ValueError(f"duplicate clock source: {source.source_id}")
            self._sources[source.source_id] = source

    def enabled(self):
        return tuple(source for source in self._sources.values() if source.enabled)

    def get(self, source_id: str) -> ClockSource:
        return self._sources[source_id]

    def independence_groups(self):
        return {source.independence_group for source in self.enabled()}
