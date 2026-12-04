#!/usr/bin/env python3
"""Explicit, disabled-by-default registration of a versioned paper bot profile.

This tool only writes runtime/bot_registry.json. It has no exchange, order,
allocation, ledger, or dispatch integration.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.agents.bot_registry import BotRegistry
from atlas.agents.fleet_router import BotProfile, Direction


def build_profile(args: argparse.Namespace) -> BotProfile:
    symbols = tuple(dict.fromkeys(x.strip().upper() for x in args.symbols.split(",") if x.strip()))
    timeframes = tuple(dict.fromkeys(x.strip() for x in args.timeframes.split(",") if x.strip()))
    return BotProfile(
        bot_id=args.bot_id.strip(),
        strategy=args.strategy_id.strip(),
        symbols=symbols,
        timeframes=timeframes,
        min_confidence=args.min_confidence,
        enabled=False,
        allowed_directions=tuple(Direction(x) for x in args.directions.split(",")),
        strategy_version=args.strategy_version.strip(),
    )


def validate_strategy_manifest(
    manifest_path: Path,
    strategy_id: str,
    strategy_version: str,
    *,
    project_root: Path = ROOT,
) -> dict:
    """Verify an immutable strategy manifest and the exact artifact bytes."""
    manifest_path = manifest_path.resolve()
    project_root = project_root.resolve()
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"strategy manifest unreadable: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != {
        "schema_version", "strategy_id", "strategy_version", "artifact", "sha256"
    }:
        raise ValueError("strategy manifest schema is invalid")
    if raw.get("schema_version") != 1:
        raise ValueError("unsupported strategy manifest schema")
    if raw.get("strategy_id") != strategy_id or raw.get("strategy_version") != strategy_version:
        raise ValueError("strategy manifest identity does not match requested profile")
    artifact_value = raw.get("artifact")
    digest_value = raw.get("sha256")
    if not isinstance(artifact_value, str) or not artifact_value.strip():
        raise ValueError("strategy artifact path is required")
    if not isinstance(digest_value, str) or len(digest_value) != 64 or any(
        c not in "0123456789abcdef" for c in digest_value
    ):
        raise ValueError("strategy artifact sha256 must be lowercase hexadecimal")
    artifact = (project_root / artifact_value).resolve()
    try:
        artifact.relative_to(project_root)
    except ValueError as exc:
        raise ValueError("strategy artifact must remain inside project root") from exc
    if not artifact.is_file():
        raise ValueError("strategy artifact file is missing")
    actual = hashlib.sha256(artifact.read_bytes()).hexdigest()
    if actual != digest_value:
        raise ValueError("strategy artifact SHA-256 mismatch")
    return {
        "strategy_id": strategy_id,
        "strategy_version": strategy_version,
        "artifact": str(artifact.relative_to(project_root)),
        "sha256": actual,
        "manifest": str(manifest_path),
        "verified": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bot-id", required=True)
    parser.add_argument("--strategy-id", required=True,
                        help="Stable strategy identifier; not a display label")
    parser.add_argument("--strategy-version", required=True)
    parser.add_argument("--symbols", required=True, help="Comma-separated uppercase symbols")
    parser.add_argument("--timeframes", required=True, help="Comma-separated intervals")
    parser.add_argument("--manifest", type=Path, required=True,
                        help="Versioned strategy manifest with artifact SHA-256")
    parser.add_argument("--min-confidence", type=float, default=0.70)
    parser.add_argument("--directions", default="LONG,SHORT")
    parser.add_argument("--registry", type=Path, default=ROOT / "runtime/bot_registry.json")
    parser.add_argument("--confirm-register", action="store_true",
                        help="Persist this profile; otherwise perform validation only")
    args = parser.parse_args(argv)

    try:
        profile = build_profile(args)
        manifest = validate_strategy_manifest(
            args.manifest, profile.strategy, profile.strategy_version, project_root=ROOT
        )
        registry = BotRegistry(args.registry)
        if any(p.bot_id == profile.bot_id for p in registry.all()):
            raise ValueError(f"bot already registered: {profile.bot_id}")
        if args.confirm_register:
            registry.register(profile)
            action = "REGISTERED_DISABLED"
        else:
            action = "VALIDATED_ONLY"
        print({
            "status": action,
            "bot_id": profile.bot_id,
            "strategy_id": profile.strategy,
            "strategy_version": profile.strategy_version,
            "symbols": list(profile.symbols),
            "timeframes": list(profile.timeframes),
            "enabled": False,
            "registry_path": str(args.registry),
            "strategy_manifest": manifest,
            "dispatch_enabled": False,
            "live_trading_enabled": False,
            "allocation_changed": False,
        })
        return 0
    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(f"REGISTRATION_BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
