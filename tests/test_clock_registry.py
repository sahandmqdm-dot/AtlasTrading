from atlas.market_data.clock_authority.registry import ClockSourceRegistry


def test_default_registry_has_two_independent_verified_primary_ntp_sources():
    registry = ClockSourceRegistry()
    verified_groups = {
        source.independence_group
        for source in registry.enabled()
        if source.protocol == "NTP"
        and source.trust_class == "PRIMARY"
        and source.independence_verified
    }

    assert {"asn_6736_ipm", "asn_13335_cloudflare"} <= verified_groups

    cloudflare = registry.get("ntp_cloudflare")
    assert cloudflare.trust_class == "PRIMARY"
    assert cloudflare.independence_group == "asn_13335_cloudflare"
    assert cloudflare.independence_verified is True
