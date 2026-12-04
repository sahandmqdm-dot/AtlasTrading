from datetime import datetime, timedelta, timezone
import pytest
from atlas.agents.fleet_router import (
    BotProfile, CentralSignal, CentralSignalRouter, Direction,
)

NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)

def signal(**kwargs):
    data = dict(signal_id="sig-001", symbol="BTCUSDT", timeframe="15m",
                direction=Direction.LONG, confidence=0.85, timestamp=NOW,
                source="atlas-core", risk_approved=True)
    data.update(kwargs)
    return CentralSignal(**data)

def profile(bot_id="trendbot", **kwargs):
    data = dict(bot_id=bot_id, strategy="trend-following", symbols=("BTCUSDT",),
                timeframes=("15m",), min_confidence=0.7, enabled=True)
    data.update(kwargs)
    return BotProfile(**data)

def test_central_router_routes_only_eligible_paper_signals_and_deduplicates():
    router = CentralSignalRouter()
    router.register(profile("trendbot"))
    router.register(profile("scalper", min_confidence=0.9))
    router.register(profile("disabled", enabled=False))
    results = router.route(signal(), now=NOW)
    assert [x.status for x in results] == ["ROUTED_PAPER_SIGNAL", "SKIPPED", "SKIPPED"]
    assert results[1].reason == "CONFIDENCE_BELOW_BOT_THRESHOLD"
    assert router.route(signal(), now=NOW)[0].status == "DUPLICATE"

def test_central_router_blocks_global_risk_gate_and_stale_signal():
    router = CentralSignalRouter()
    router.register(profile())
    assert router.route(signal(risk_approved=False), now=NOW)[0].status == "BLOCKED"
    assert router.route(signal(signal_id="old", timestamp=NOW-timedelta(minutes=3)), now=NOW)[0].reason == "STALE_SIGNAL"

def test_central_router_respects_symbol_timeframe_direction_and_disabled_profile():
    router = CentralSignalRouter()
    router.register(profile("wrong", symbols=("ETHUSDT",)))
    router.register(profile("tf", timeframes=("1h",)))
    router.register(profile("short", allowed_directions=(Direction.SHORT,)))
    assert [x.reason for x in router.route(signal(), now=NOW)] == [
        "SYMBOL_NOT_ALLOWED", "TIMEFRAME_NOT_ALLOWED", "DIRECTION_NOT_ALLOWED"
    ]

def test_profiles_and_signals_reject_invalid_values():
    with pytest.raises(ValueError):
        profile(min_confidence=float("nan"))
    with pytest.raises(ValueError):
        signal(confidence=float("inf"))
    with pytest.raises(ValueError):
        signal(timestamp=datetime(2026, 11, 29, 10))

def test_router_requires_strict_boolean_and_bounds_dedup_memory():
    router = CentralSignalRouter(max_dedup_entries=2)
    router.register(profile())
    with pytest.raises(TypeError):
        router.set_enabled("trendbot", 1)
    for i in range(3):
        router.route(signal(signal_id=f"sig-{i}"), now=NOW)
    assert router.route(signal(signal_id="sig-0"), now=NOW)[0].status == "ROUTED_PAPER_SIGNAL"
