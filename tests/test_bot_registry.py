import json
import pytest
from atlas.agents.bot_registry import BotRegistry
from atlas.agents.fleet_router import BotProfile, Direction

def make_profile(bot_id="paperbot", enabled=False):
    return BotProfile(bot_id, "momentum", ("BTCUSDT",), ("15m",), 0.7, enabled,
                     (Direction.LONG, Direction.SHORT))

def test_registry_persist_roundtrip_and_enable(tmp_path):
    path = tmp_path / "registry.json"
    reg = BotRegistry(path)
    reg.register(make_profile())
    reg.set_enabled("paperbot", True)
    loaded = BotRegistry(path)
    assert loaded.get("paperbot").enabled is True
    assert loaded.get("paperbot").symbols == ("BTCUSDT",)

def test_registry_duplicate_and_type_guard(tmp_path):
    reg = BotRegistry(tmp_path / "r.json")
    reg.register(make_profile())
    with pytest.raises(ValueError):
        reg.register(make_profile())
    with pytest.raises(TypeError):
        reg.set_enabled("paperbot", 1)

def test_registry_rejects_duplicate_ids_in_file(tmp_path):
    p = tmp_path / "r.json"
    profile = BotRegistry._encode(make_profile())
    p.write_text(json.dumps([profile, profile]), encoding="utf-8")
    with pytest.raises(ValueError):
        BotRegistry(p)
