import json
from argparse import Namespace

import pytest

from atlas.agents.bot_registry import BotRegistry
from scripts.android import register_paper_bot as registration
from scripts.android.register_paper_bot import build_profile, main, validate_strategy_manifest
import hashlib


def args(**overrides):
    values = dict(
        bot_id="btc_momo",
        strategy_id="momentum_v2",
        strategy_version="2.0.1",
        symbols="BTCUSDT,ETHUSDT,BTCUSDT",
        timeframes="15m,1h",
        min_confidence=0.72,
        directions="LONG,SHORT",
        manifest=None,
    )
    values.update(overrides)
    return Namespace(**values)


def test_build_profile_normalizes_and_defaults_disabled():
    profile = build_profile(args())
    assert profile.symbols == ("BTCUSDT", "ETHUSDT")
    assert profile.timeframes == ("15m", "1h")
    assert profile.strategy == "momentum_v2"
    assert profile.strategy_version == "2.0.1"
    assert profile.enabled is False


def _prepare_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(registration, "ROOT", tmp_path)
    artifact = tmp_path / "strategies/momentum.py"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("def signal(): return 'WAIT'\n", encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    manifest = artifact.parent / "manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "strategy_id": "momentum_v2",
        "strategy_version": "2.0.1",
        "artifact": "strategies/momentum.py",
        "sha256": digest,
    }), encoding="utf-8")
    return manifest


def test_cli_validation_does_not_write_registry(tmp_path, monkeypatch):
    manifest = _prepare_manifest(tmp_path, monkeypatch)
    path = tmp_path / "registry.json"
    assert main([
        "--bot-id", "btc_momo", "--strategy-id", "momentum_v2",
        "--strategy-version", "2.0.1", "--symbols", "BTCUSDT",
        "--timeframes", "15m", "--registry", str(path), "--manifest", str(manifest),
    ]) == 0
    assert not path.exists()


def test_cli_requires_explicit_confirmation_to_persist(tmp_path, monkeypatch):
    manifest = _prepare_manifest(tmp_path, monkeypatch)
    path = tmp_path / "registry.json"
    assert main([
        "--bot-id", "btc_momo", "--strategy-id", "momentum_v2",
        "--strategy-version", "2.0.1", "--symbols", "BTCUSDT",
        "--timeframes", "15m", "--registry", str(path), "--manifest", str(manifest), "--confirm-register",
    ]) == 0
    profile = BotRegistry(path).get("btc_momo")
    assert profile.enabled is False
    assert profile.strategy_version == "2.0.1"


def test_cli_rejects_duplicate_registration(tmp_path, monkeypatch):
    manifest = _prepare_manifest(tmp_path, monkeypatch)
    path = tmp_path / "registry.json"
    argv = [
        "--bot-id", "btc_momo", "--strategy-id", "momentum_v2",
        "--strategy-version", "2.0.1", "--symbols", "BTCUSDT",
        "--timeframes", "15m", "--registry", str(path), "--manifest", str(manifest), "--confirm-register",
    ]
    assert main(argv) == 0
    assert main(argv) == 2
    assert len(BotRegistry(path).all()) == 1


def test_cli_rejects_invalid_version_without_mutation(tmp_path, monkeypatch):
    manifest = _prepare_manifest(tmp_path, monkeypatch)
    path = tmp_path / "registry.json"
    assert main([
        "--bot-id", "btc_momo", "--strategy-id", "momentum_v2",
        "--strategy-version", "../mutable", "--symbols", "BTCUSDT",
        "--timeframes", "15m", "--registry", str(path), "--manifest", str(manifest), "--confirm-register",
    ]) == 2
    assert not path.exists()


def test_manifest_rejects_artifact_hash_mismatch(tmp_path):
    manifest = tmp_path / "manifest.json"
    artifact = tmp_path / "strategy.py"
    artifact.write_text("pass\n", encoding="utf-8")
    manifest.write_text(json.dumps({
        "schema_version": 1, "strategy_id": "momentum_v2",
        "strategy_version": "2.0.1", "artifact": "strategy.py",
        "sha256": "0" * 64,
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        validate_strategy_manifest(manifest, "momentum_v2", "2.0.1", project_root=tmp_path)


def test_manifest_rejects_path_escape(tmp_path):
    artifact = tmp_path.parent / "outside.py"
    artifact.write_text("pass\n", encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "strategy_id": "momentum_v2",
        "strategy_version": "2.0.1", "artifact": "../outside.py",
        "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="inside project root"):
        validate_strategy_manifest(manifest, "momentum_v2", "2.0.1", project_root=tmp_path)


def test_manifest_rejects_identity_mismatch(tmp_path):
    artifact = tmp_path / "strategy.py"
    artifact.write_text("pass\n", encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "strategy_id": "other",
        "strategy_version": "2.0.1", "artifact": "strategy.py",
        "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="identity"):
        validate_strategy_manifest(manifest, "momentum_v2", "2.0.1", project_root=tmp_path)


def test_manifest_accepts_exact_versioned_artifact(tmp_path):
    artifact = tmp_path / "strategy.py"
    artifact.write_text("pass\n", encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "strategy_id": "momentum_v2",
        "strategy_version": "2.0.1", "artifact": "strategy.py",
        "sha256": digest,
    }), encoding="utf-8")
    result = validate_strategy_manifest(manifest, "momentum_v2", "2.0.1", project_root=tmp_path)
    assert result["verified"] is True
    assert result["sha256"] == digest
