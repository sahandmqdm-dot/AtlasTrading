"""Fail-closed adapter from Chief Intelligence to the paper bot fleet.

This is the only supported bridge for converting a Chief paper candidate into
per-bot paper-ledger entries. It has no exchange client or live-order path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from math import isfinite
from typing import Any

from atlas.agents.fleet_router import CentralSignal, CentralSignalRouter, Direction
from atlas.agents.paper_fleet_coordinator import FleetPaperResult, PaperFleetCoordinator
from atlas.agents.paper_edge_gate import validate_paper_edge


@dataclass(frozen=True, slots=True)
class BrainFleetPreviewResult:
    ready: bool
    reason: str
    allocations: tuple[Any, ...] = ()


@dataclass(frozen=True, slots=True)
class BrainFleetDispatchResult:
    accepted: bool
    reason: str
    signal_id: str | None = None
    fleet_result: FleetPaperResult | None = None


class PaperFleetBrainBridge:
    """Connect a validated Chief candidate to paper bots after independent risk checks.

    The bridge deliberately does not accept a caller-supplied `risk_approved`
    boolean. It derives eligibility from the immutable Chief decision, the
    independently calculated Futures risk report, and the exact mark snapshot.
    """

    def __init__(
        self,
        coordinator: PaperFleetCoordinator | None,
        *,
        max_decision_age_seconds: int = 90,
        max_mark_age_seconds: int = 30,
        max_tier_age_seconds: int = 900,
    ) -> None:
        for name, value in (
            ("max_decision_age_seconds", max_decision_age_seconds),
            ("max_mark_age_seconds", max_mark_age_seconds),
            ("max_tier_age_seconds", max_tier_age_seconds),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.coordinator = coordinator
        self.max_decision_age_seconds = max_decision_age_seconds
        self.max_mark_age_seconds = max_mark_age_seconds
        self.max_tier_age_seconds = max_tier_age_seconds

    @staticmethod
    def _aware(value: Any) -> bool:
        return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None

    @staticmethod
    def _positive(value: Any) -> bool:
        return (
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and isfinite(float(value))
            and float(value) > 0
        )

    def _validate(
        self,
        decision: Any,
        risk_report: Any,
        mark_data: Any,
        *,
        now: datetime,
    ) -> str | None:
        if not self._aware(now):
            return "CLOCK_NOT_TIMEZONE_AWARE"
        if decision is None:
            return "CHIEF_DECISION_MISSING"
        if getattr(decision, "status", None) != "PAPER_CANDIDATE":
            return "CHIEF_STATUS_NOT_PAPER_CANDIDATE"
        if getattr(decision, "recommendation", None) not in {"BUY", "SELL"}:
            return "CHIEF_RECOMMENDATION_NOT_DIRECTIONAL"
        if getattr(decision, "direction", None) not in {"LONG", "SHORT"}:
            return "CHIEF_DIRECTION_INVALID"
        if getattr(decision, "execution_authorization", "NONE") != "NONE":
            return "UNEXPECTED_EXECUTION_AUTHORIZATION"
        if getattr(decision, "blockers", ()):
            return "CHIEF_HAS_BLOCKERS"
        if not self._aware(getattr(decision, "generated_at", None)):
            return "CHIEF_TIMESTAMP_INVALID"
        if not self._aware(getattr(decision, "expires_at", None)):
            return "CHIEF_EXPIRY_INVALID"
        current = now.astimezone(UTC)
        generated = decision.generated_at.astimezone(UTC)
        expires = decision.expires_at.astimezone(UTC)
        age = (current - generated).total_seconds()
        if age < -5 or age > self.max_decision_age_seconds or current > expires:
            return "CHIEF_DECISION_STALE_OR_EXPIRED"
        evidence_strength = getattr(decision, "evidence_strength_score", None)
        if not self._positive(evidence_strength) or float(evidence_strength) > 1.0:
            return "CHIEF_EVIDENCE_STRENGTH_INVALID"
        if not all(self._positive(getattr(decision, field, None)) for field in (
            "entry", "stop_loss", "take_profit", "quantity", "notional", "risk_quote"
        )):
            return "CHIEF_BRACKET_OR_SIZING_INVALID"
        expected_notional = float(decision.entry) * float(decision.quantity)
        expected_risk = float(decision.notional) * abs(float(decision.entry) - float(decision.stop_loss)) / float(decision.entry)
        if abs(float(decision.notional) - expected_notional) > max(1e-8, float(decision.notional) * 1e-6):
            return "CHIEF_QUANTITY_NOTIONAL_MISMATCH"
        if abs(float(decision.risk_quote) - expected_risk) > max(1e-8, float(decision.risk_quote) * 1e-6):
            return "CHIEF_STOP_RISK_MISMATCH"
        if not self._positive(getattr(decision, "reward_risk_net_estimate", None)):
            return "CHIEF_NET_REWARD_RISK_INVALID"

        if risk_report is None or getattr(risk_report, "allowed", False) is not True:
            return "FUTURES_RISK_NOT_APPROVED"
        if getattr(risk_report, "status", None) not in {"NORMAL", "WARNING"}:
            return "FUTURES_RISK_STATUS_BLOCKED"
        if str(getattr(risk_report, "symbol", "")).upper() != str(decision.symbol).upper():
            return "FUTURES_RISK_SYMBOL_MISMATCH"
        risk_direction = getattr(risk_report, "direction", None)
        risk_direction = getattr(risk_direction, "value", risk_direction)
        if risk_direction != decision.direction:
            return "FUTURES_RISK_DIRECTION_MISMATCH"
        if not self._aware(getattr(risk_report, "mark_fetched_at", None)):
            return "RISK_MARK_TIMESTAMP_INVALID"
        if not self._aware(getattr(risk_report, "tier_fetched_at", None)):
            return "RISK_TIER_TIMESTAMP_INVALID"
        if not self._positive(getattr(risk_report, "mark_price", None)):
            return "RISK_REPORT_MARK_PRICE_INVALID"
        if not isinstance(getattr(risk_report, "mark_price_source", None), str) or not risk_report.mark_price_source.strip():
            return "RISK_REPORT_MARK_SOURCE_INVALID"
        if not isinstance(getattr(risk_report, "tier_source", None), str) or not risk_report.tier_source.strip():
            return "RISK_REPORT_TIER_SOURCE_INVALID"
        mark_age = (current - risk_report.mark_fetched_at.astimezone(UTC)).total_seconds()
        tier_age = (current - risk_report.tier_fetched_at.astimezone(UTC)).total_seconds()
        if mark_age < -5 or mark_age > self.max_mark_age_seconds:
            return "RISK_MARK_STALE_OR_FUTURE"
        if tier_age < -5 or tier_age > self.max_tier_age_seconds:
            return "RISK_TIER_STALE_OR_FUTURE"

        if not isinstance(mark_data, dict):
            return "MARK_SNAPSHOT_MISSING"
        try:
            mark_price = float(mark_data["mark_price"])
            mark_time = datetime.fromisoformat(str(mark_data["timestamp"]))
        except (KeyError, TypeError, ValueError):
            return "MARK_SNAPSHOT_MALFORMED"
        if not self._positive(mark_price) or not self._aware(mark_time):
            return "MARK_SNAPSHOT_INVALID"
        if str(mark_data.get("symbol", "")).upper() != str(decision.symbol).upper():
            return "MARK_SNAPSHOT_SYMBOL_MISMATCH"
        if mark_data.get("source") != getattr(risk_report, "mark_price_source", None):
            return "MARK_SNAPSHOT_SOURCE_MISMATCH"
        if abs(mark_price - float(getattr(risk_report, "mark_price", 0) or 0)) > max(1e-9, mark_price * 1e-8):
            return "MARK_SNAPSHOT_PRICE_MISMATCH"
        if mark_time != risk_report.mark_fetched_at:
            return "MARK_SNAPSHOT_TIMESTAMP_MISMATCH"
        snapshot_age = (current - mark_time.astimezone(UTC)).total_seconds()
        if snapshot_age < -5 or snapshot_age > self.max_mark_age_seconds:
            return "MARK_SNAPSHOT_STALE_OR_FUTURE"

        if decision.recommendation != ("BUY" if decision.direction == "LONG" else "SELL"):
            return "CHIEF_DIRECTION_RECOMMENDATION_MISMATCH"
        if decision.entry <= decision.stop_loss if decision.direction == "LONG" else decision.entry >= decision.stop_loss:
            return "CHIEF_STOP_ON_WRONG_SIDE"
        if decision.entry >= decision.take_profit if decision.direction == "LONG" else decision.entry <= decision.take_profit:
            return "CHIEF_TARGET_ON_WRONG_SIDE"
        return None

    def preview(
        self,
        decision: Any,
        risk_report: Any,
        mark_data: Any,
        *,
        allocation_book: Any,
        profiles: Any,
        edge_report: dict | None = None,
        now: datetime | None = None,
    ) -> BrainFleetPreviewResult:
        """Validate a Chief candidate and calculate per-bot paper sizing without mutation."""
        current = now or datetime.now(UTC)
        edge = validate_paper_edge(decision, edge_report)
        if not edge["ready"]:
            return BrainFleetPreviewResult(False, "PAPER_EDGE_GATE:" + ",".join(edge["reasons"]))
        reason = self._validate(decision, risk_report, mark_data, now=current)
        if reason:
            return BrainFleetPreviewResult(False, reason)
        if allocation_book is None:
            return BrainFleetPreviewResult(False, "FLEET_ALLOCATION_POLICY_MISSING")
        try:
            allocations = allocation_book.allocate(decision, profiles)
        except (TypeError, ValueError, AttributeError) as exc:
            return BrainFleetPreviewResult(False, f"FLEET_ALLOCATION_INVALID:{type(exc).__name__}")
        if not allocations:
            return BrainFleetPreviewResult(False, "NO_ELIGIBLE_CONFIGURED_BOTS")
        return BrainFleetPreviewResult(True, "FLEET_PREVIEW_READY", tuple(allocations))

    def dispatch(
        self,
        decision: Any,
        risk_report: Any,
        mark_data: Any,
        *,
        allocation_book: Any,
        edge_report: dict | None = None,
        now: datetime | None = None,
    ) -> BrainFleetDispatchResult:
        """Route and paper-open a Chief candidate using only policy-derived sizing."""
        current = now or datetime.now(UTC)
        edge = validate_paper_edge(decision, edge_report)
        if not edge["ready"]:
            return BrainFleetDispatchResult(False, "PAPER_EDGE_GATE:" + ",".join(edge["reasons"]))
        reason = self._validate(decision, risk_report, mark_data, now=current)
        if reason:
            return BrainFleetDispatchResult(False, reason)
        if self.coordinator is None:
            return BrainFleetDispatchResult(False, "PAPER_FLEET_COORDINATOR_UNAVAILABLE")
        if allocation_book is None:
            return BrainFleetDispatchResult(False, "FLEET_ALLOCATION_POLICY_MISSING")

        profiles = self.coordinator.router.profiles()
        profile_ids = {profile.bot_id for profile in profiles}
        policy_ids = {policy.bot_id for policy in allocation_book.policies}
        if profile_ids != policy_ids:
            return BrainFleetDispatchResult(False, "FLEET_POLICY_PROFILE_MISMATCH")
        try:
            allocations = allocation_book.allocate(decision, profiles)
        except (TypeError, ValueError, AttributeError) as exc:
            return BrainFleetDispatchResult(False, f"FLEET_ALLOCATION_INVALID:{type(exc).__name__}")
        if not allocations:
            return BrainFleetDispatchResult(False, "NO_ELIGIBLE_CONFIGURED_BOTS")

        quantities = {item.bot_id: item.quantity for item in allocations}
        risk_budgets = {item.bot_id: item.risk_budget_quote for item in allocations}
        canonical = "|".join((
            str(decision.symbol).upper(),
            str(decision.timeframe),
            str(decision.direction),
            decision.generated_at.astimezone(UTC).isoformat(),
            str(decision.entry),
            str(decision.stop_loss),
            str(decision.take_profit),
        ))
        signal_id = "chief-" + sha256(canonical.encode("utf-8")).hexdigest()[:32]
        signal = CentralSignal(
            signal_id=signal_id,
            symbol=str(decision.symbol).upper(),
            timeframe=str(decision.timeframe),
            direction=Direction(decision.direction),
            confidence=float(decision.evidence_strength_score),
            timestamp=decision.generated_at,
            source="atlas-chief-intelligence",
            # This flag is set only after the independent validation above.
            risk_approved=True,
        )
        stop_distance_pct = abs(float(decision.entry) - float(decision.stop_loss)) / float(decision.entry) * 100.0
        if not 0 < stop_distance_pct <= 100:
            return BrainFleetDispatchResult(False, "CHIEF_STOP_DISTANCE_INVALID", signal_id)
        result = self.coordinator.process(
            signal,
            price=float(decision.entry),
            quantities=quantities,
            risk_budgets=risk_budgets,
            stop_distance_pct=stop_distance_pct,
            now=current,
        )
        if result.blocked_reason:
            return BrainFleetDispatchResult(False, result.blocked_reason, signal_id, result)
        if not result.opened:
            return BrainFleetDispatchResult(False, "NO_BOT_ACCEPTED_OR_NO_PAPER_ALLOCATION_OPENED", signal_id, result)
        return BrainFleetDispatchResult(True, "PAPER_FLEET_OPENED", signal_id, result)
