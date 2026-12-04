"""Validated per-bot paper allocation policies; no execution interfaces."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
import re
from pathlib import Path
import tempfile
from typing import Any, Iterable


@dataclass(frozen=True, slots=True)
class BotAllocationPolicy:
    bot_id: str
    allocation_weight: float
    capital_quote: float
    max_notional_quote: float
    max_risk_quote: float

    def __post_init__(self) -> None:
        if not isinstance(self.bot_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{2,40}", self.bot_id):
            raise ValueError("bot_id must be a 2-40 character safe identifier")
        for name, value in (
            ("allocation_weight", self.allocation_weight),
            ("capital_quote", self.capital_quote),
            ("max_notional_quote", self.max_notional_quote),
            ("max_risk_quote", self.max_risk_quote),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError(f"{name} must be finite")
        if not 0 < float(self.allocation_weight) <= 1:
            raise ValueError("allocation_weight must be in (0,1]")
        if self.capital_quote <= 0 or self.max_notional_quote <= 0 or self.max_risk_quote <= 0:
            raise ValueError("bot capital/notional/risk caps must be positive")
        if self.max_notional_quote > self.capital_quote:
            raise ValueError("max_notional_quote cannot exceed capital_quote at 1x paper leverage")
        if self.max_risk_quote > self.max_notional_quote:
            raise ValueError("max_risk_quote cannot exceed max_notional_quote")


@dataclass(frozen=True, slots=True)
class FleetAllocation:
    bot_id: str
    quantity: float
    notional_quote: float
    risk_budget_quote: float
    allocation_weight: float


@dataclass(frozen=True, slots=True)
class FleetAllocationBook:
    policies: tuple[BotAllocationPolicy, ...]
    max_total_notional_quote: float
    max_total_risk_quote: float
    quote_asset: str = "USDT"

    def __post_init__(self) -> None:
        if len({p.bot_id for p in self.policies}) != len(self.policies):
            raise ValueError("duplicate bot allocation policy")
        for name, value in (
            ("max_total_notional_quote", self.max_total_notional_quote),
            ("max_total_risk_quote", self.max_total_risk_quote),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if self.max_total_risk_quote > self.max_total_notional_quote:
            raise ValueError("total risk cap cannot exceed total notional cap")
        if self.quote_asset != "USDT":
            raise ValueError("only USDT-quoted linear Futures allocations are supported")
        if sum(float(p.allocation_weight) for p in self.policies) > 1.0 + 1e-12:
            raise ValueError("sum of bot allocation weights cannot exceed 1.0")

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "FleetAllocationBook":
        if not isinstance(raw, dict) or set(raw) != {
            "version", "quote_asset", "max_total_notional_quote", "max_total_risk_quote", "bots"
        }:
            raise ValueError("allocation config has invalid root keys")
        if raw["version"] != 1 or not isinstance(raw["bots"], list):
            raise ValueError("unsupported allocation config version or bots schema")
        policies = []
        for row in raw["bots"]:
            if not isinstance(row, dict) or set(row) != {
                "bot_id", "allocation_weight", "capital_quote", "max_notional_quote", "max_risk_quote"
            }:
                raise ValueError("allocation policy has invalid keys")
            policies.append(BotAllocationPolicy(**row))
        return cls(
            tuple(policies),
            raw["max_total_notional_quote"],
            raw["max_total_risk_quote"],
            raw["quote_asset"],
        )

    @classmethod
    def load(cls, path: str | Path) -> "FleetAllocationBook":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def save(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "quote_asset": self.quote_asset,
            "max_total_notional_quote": self.max_total_notional_quote,
            "max_total_risk_quote": self.max_total_risk_quote,
            "bots": [
                {
                    "bot_id": p.bot_id,
                    "allocation_weight": p.allocation_weight,
                    "capital_quote": p.capital_quote,
                    "max_notional_quote": p.max_notional_quote,
                    "max_risk_quote": p.max_risk_quote,
                }
                for p in self.policies
            ],
        }
        fd, temporary = tempfile.mkstemp(prefix=".bot-allocations-", suffix=".tmp", dir=destination.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def allocate(self, decision: Any, profiles: Iterable[Any]) -> tuple[FleetAllocation, ...]:
        """Split a validated Chief candidate across eligible bot profiles.

        Caps only reduce exposure; no policy can increase the Chief-approved size.
        """
        for field in ("entry", "quantity", "notional", "risk_quote", "evidence_strength_score"):
            value = getattr(decision, field, None)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or value <= 0:
                raise ValueError(f"Chief decision has invalid {field}")
        if getattr(decision, "status", None) != "PAPER_CANDIDATE":
            return ()
        if getattr(decision, "direction", None) not in {"LONG", "SHORT"}:
            return ()
        profile_map = {p.bot_id: p for p in profiles}
        eligible: list[tuple[BotAllocationPolicy, Any, float]] = []
        for policy in self.policies:
            profile = profile_map.get(policy.bot_id)
            if profile is None or not profile.enabled:
                continue
            if decision.symbol not in profile.symbols or decision.timeframe not in profile.timeframes:
                continue
            if decision.direction not in {d.value for d in profile.allowed_directions}:
                continue
            if float(decision.evidence_strength_score) < float(profile.min_confidence):
                continue
            scale = min(
                float(policy.allocation_weight),
                float(policy.capital_quote) / float(decision.notional),
                float(policy.max_notional_quote) / float(decision.notional),
                float(policy.max_risk_quote) / float(decision.risk_quote),
            )
            if scale > 0:
                eligible.append((policy, profile, scale))
        if not eligible:
            return ()
        total_notional = sum(float(decision.notional) * scale for _, _, scale in eligible)
        total_risk = sum(float(decision.risk_quote) * scale for _, _, scale in eligible)
        fleet_scale = min(
            1.0,
            float(self.max_total_notional_quote) / total_notional,
            float(self.max_total_risk_quote) / total_risk,
        )
        allocations = []
        for policy, _, scale in eligible:
            final_scale = scale * fleet_scale
            allocations.append(FleetAllocation(
                bot_id=policy.bot_id,
                quantity=float(decision.quantity) * final_scale,
                notional_quote=float(decision.notional) * final_scale,
                risk_budget_quote=float(decision.risk_quote) * final_scale,
                allocation_weight=final_scale,
            ))
        return tuple(allocations)
