import json
import pytest
from atlas.agents.bot_registry import BotRegistry
from atlas.agents.fleet_router import BotProfile, Direction

def make_profile(bot_id="paperbot", enabled=False, strategy_version=None):
    return BotProfile(bot_id, "momentum", ("BTCUSDT",), ("15m",), 0.7, enabled,
                     (Direction.LONG, Direction.SHORT), strategy_version)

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


def test_legacy_profile_without_version_loads_but_remains_unversioned(tmp_path):
    path = tmp_path / "legacy.json"
    legacy = BotRegistry._encode(make_profile())
    legacy.pop("strategy_version", None)
    path.write_text(json.dumps([legacy]), encoding="utf-8")
    loaded = BotRegistry(path)
    assert loaded.get("paperbot").strategy_version is None


def test_strategy_version_roundtrip_and_enable_preserves_version(tmp_path):
    path = tmp_path / "versioned.json"
    reg = BotRegistry(path)
    reg.register(make_profile(strategy_version="2.1.0"))
    reg.set_enabled("paperbot", True)
    loaded = BotRegistry(path)
    assert loaded.get("paperbot").strategy_version == "2.1.0"


def test_invalid_strategy_version_rejected():
    with pytest.raises(ValueError):
        make_profile(strategy_version="../mutable")


def test_register_rolls_back_memory_when_persistence_fails(tmp_path, monkeypatch):
    reg = BotRegistry(tmp_path / "registry.json")
    def fail_save():
        raise OSError("disk full")
    monkeypatch.setattr(reg, "save", fail_save)
    with pytest.raises(OSError):
        reg.register(make_profile())
    assert reg.all() == ()


def test_set_enabled_rolls_back_memory_when_persistence_fails(tmp_path, monkeypatch):
    reg = BotRegistry(tmp_path / "registry.json")
    reg.register(make_profile(), persist=False)
    def fail_save():
        raise OSError("disk full")
    monkeypatch.setattr(reg, "save", fail_save)
    with pytest.raises(OSError):
        reg.set_enabled("paperbot", True)
    assert reg.get("paperbot").enabled is False
