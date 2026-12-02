"""Fail-closed live execution control plane.

This module does not connect to an exchange and never submits orders. It provides
runtime arming, one-order confirmation, and emergency-stop semantics for a future
broker adapter. Production integration must obtain readiness from trusted server-
side checks, not browser-supplied booleans.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from threading import RLock
from typing import Callable


class ExecutionBlocked(RuntimeError):
    """Raised when an execution state transition is not permitted."""


class ExecutionMode(StrEnum):
    PAPER = "PAPER"
    LIVE_DISARMED = "LIVE_DISARMED"
    LIVE_ARMED = "LIVE_ARMED"
    HALTED = "HALTED"


@dataclass(frozen=True, slots=True)
class LiveReadiness:
    """Server-verified prerequisites; all must be true before live arming."""

    operator_authenticated: bool
    exchange_connected: bool
    account_readable: bool
    trade_permission: bool
    withdrawals_disabled: bool
    ip_allowlisted: bool
    account_eligible: bool
    risk_engine_healthy: bool
    market_data_fresh: bool
    clock_synchronized: bool

    def missing(self) -> tuple[str, ...]:
        return tuple(
            name
            for name, value in (
                ("operator_authenticated", self.operator_authenticated),
                ("exchange_connected", self.exchange_connected),
                ("account_readable", self.account_readable),
                ("trade_permission", self.trade_permission),
                ("withdrawals_disabled", self.withdrawals_disabled),
                ("ip_allowlisted", self.ip_allowlisted),
                ("account_eligible", self.account_eligible),
                ("risk_engine_healthy", self.risk_engine_healthy),
                ("market_data_fresh", self.market_data_fresh),
                ("clock_synchronized", self.clock_synchronized),
            )
            if value is not True
        )


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """Canonical order proposal; exchange-specific precision is checked later."""

    symbol: str
    side: str
    quantity: Decimal
    order_type: str
    client_order_id: str
    limit_price: Decimal | None = None
    reduce_only: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not re.fullmatch(
            r"[A-Z0-9][A-Z0-9_-]{1,39}", self.symbol
        ):
            raise ValueError("symbol must be uppercase canonical alphanumeric")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")
        if self.order_type not in {"MARKET", "LIMIT"}:
            raise ValueError("order_type must be MARKET or LIMIT")
        if (
            not isinstance(self.quantity, Decimal)
            or not self.quantity.is_finite()
            or self.quantity <= 0
        ):
            raise ValueError("quantity must be a finite positive Decimal")
        if self.order_type == "LIMIT":
            if (
                not isinstance(self.limit_price, Decimal)
                or not self.limit_price.is_finite()
                or self.limit_price <= 0
            ):
                raise ValueError("LIMIT orders require a finite positive limit_price")
        elif self.limit_price is not None:
            raise ValueError("MARKET orders must not include limit_price")
        if not isinstance(self.client_order_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,36}", self.client_order_id
        ):
            raise ValueError("client_order_id must be 1-36 safe characters")
        if not isinstance(self.reduce_only, bool):
            raise ValueError("reduce_only must be boolean")


@dataclass(frozen=True, slots=True)
class OrderTicket:
    ticket_id: str
    symbol: str
    side: str
    quantity: Decimal
    order_type: str
    limit_price: Decimal | None
    reduce_only: bool
    estimated_notional: Decimal
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ExecutionGrant:
    """One-use authorization; a future adapter must consume it immediately."""

    ticket_id: str
    nonce: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ControlStatus:
    mode: ExecutionMode
    dry_run: bool
    live_release_enabled: bool
    kill_switch_latched: bool
    pending_tickets: int


@dataclass(slots=True)
class _TicketState:
    ticket: OrderTicket
    digest: str
    confirmed: bool = False


@dataclass(slots=True)
class _GrantState:
    grant: ExecutionGrant
    digest: str
    consumed: bool = False


def _positive_decimal(name: str, value: Decimal) -> None:
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or value <= 0
    ):
        raise ValueError(f"{name} must be a finite positive Decimal")


def _intent_digest(intent: OrderIntent) -> str:
    payload = {
        "symbol": intent.symbol,
        "side": intent.side,
        "quantity": str(intent.quantity),
        "order_type": intent.order_type,
        "limit_price": str(intent.limit_price) if intent.limit_price is not None else None,
        "client_order_id": intent.client_order_id,
        "reduce_only": intent.reduce_only,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class LiveExecutionController:
    """Thread-safe arming and per-order authorization state machine.

    Safe defaults are intentionally immutable at runtime: live execution cannot
    be armed while DRY_RUN is true or the release capability is false. Setting
    an environment variable or changing a dashboard toggle cannot bypass this.
    """

    ARM_PHRASE = "ARM LIVE TRADING"
    ORDER_PHRASE = "CONFIRM ORDER"
    RESET_PHRASE = "RESET EMERGENCY STOP"

    def __init__(
        self,
        *,
        dry_run: bool = True,
        live_release_enabled: bool = False,
        ticket_ttl_seconds: int = 20,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(dry_run, bool) or not isinstance(live_release_enabled, bool):
            raise TypeError("execution flags must be booleans")
        if (
            isinstance(ticket_ttl_seconds, bool)
            or not isinstance(ticket_ttl_seconds, int)
            or not 1 <= ticket_ttl_seconds <= 60
        ):
            raise ValueError("ticket_ttl_seconds must be between 1 and 60")
        self._dry_run = dry_run
        self._live_release_enabled = live_release_enabled
        self._ttl = ticket_ttl_seconds
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = RLock()
        self._mode = ExecutionMode.PAPER if dry_run else ExecutionMode.LIVE_DISARMED
        self._kill_latched = False
        self._tickets: dict[str, _TicketState] = {}
        self._grants: dict[str, _GrantState] = {}
        self._client_order_ids: set[str] = set()

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ExecutionBlocked("controller clock must return timezone-aware datetime")
        return value.astimezone(UTC)

    def status(self) -> ControlStatus:
        with self._lock:
            return ControlStatus(
                mode=self._mode,
                dry_run=self._dry_run,
                live_release_enabled=self._live_release_enabled,
                kill_switch_latched=self._kill_latched,
                pending_tickets=sum(not item.confirmed for item in self._tickets.values()),
            )

    def arm_live(self, readiness: LiveReadiness, *, confirmation: str) -> None:
        """Arm only after all trusted readiness checks and an explicit operator action."""
        with self._lock:
            if self._kill_latched:
                raise ExecutionBlocked("emergency kill switch is latched")
            if self._dry_run:
                raise ExecutionBlocked("DRY_RUN is enabled; live arming is prohibited")
            if not self._live_release_enabled:
                raise ExecutionBlocked("this build has no approved live-execution release")
            if not isinstance(readiness, LiveReadiness):
                raise TypeError("readiness must be a LiveReadiness instance")
            missing = readiness.missing()
            if missing:
                raise ExecutionBlocked("live readiness checks failed: " + ", ".join(missing))
            if confirmation != self.ARM_PHRASE:
                raise ExecutionBlocked("explicit live-arming confirmation is required")
            self._mode = ExecutionMode.LIVE_ARMED
            self._tickets.clear()
            self._grants.clear()

    def disarm(self) -> None:
        """Disarm immediately and invalidate every pending authorization."""
        with self._lock:
            self._mode = (
                ExecutionMode.HALTED
                if self._kill_latched
                else (ExecutionMode.PAPER if self._dry_run else ExecutionMode.LIVE_DISARMED)
            )
            self._tickets.clear()
            self._grants.clear()

    def emergency_stop(self, reason: str) -> None:
        """Latch the kill switch; all tickets and grants become unusable."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("an emergency-stop reason is required")
        with self._lock:
            self._kill_latched = True
            self._mode = ExecutionMode.HALTED
            self._tickets.clear()
            self._grants.clear()

    def reset_kill_switch(self, *, confirmation: str) -> None:
        """Reset only to DISARMED; this never re-arms live execution."""
        with self._lock:
            if not self._kill_latched:
                raise ExecutionBlocked("emergency kill switch is not latched")
            if confirmation != self.RESET_PHRASE:
                raise ExecutionBlocked("explicit emergency-stop reset confirmation is required")
            self._kill_latched = False
            self._mode = ExecutionMode.PAPER if self._dry_run else ExecutionMode.LIVE_DISARMED
            self._tickets.clear()
            self._grants.clear()

    def issue_order_ticket(
        self,
        intent: OrderIntent,
        *,
        reference_price: Decimal,
        max_order_notional: Decimal,
        risk_approved: bool,
    ) -> OrderTicket:
        """Create a short-lived review ticket; this method never sends an order."""
        with self._lock:
            self._require_armed()
            _positive_decimal("reference_price", reference_price)
            _positive_decimal("max_order_notional", max_order_notional)
            if risk_approved is not True:
                raise ExecutionBlocked("risk engine did not approve this order")
            if intent.client_order_id in self._client_order_ids:
                raise ExecutionBlocked("duplicate client_order_id")
            notional = intent.quantity * (
                intent.limit_price if intent.limit_price is not None else reference_price
            )
            if not notional.is_finite() or notional <= 0:
                raise ExecutionBlocked("computed order notional is invalid")
            if notional > max_order_notional:
                raise ExecutionBlocked("order notional exceeds configured maximum")
            now = self._now()
            ticket = OrderTicket(
                ticket_id=secrets.token_urlsafe(24),
                symbol=intent.symbol,
                side=intent.side,
                quantity=intent.quantity,
                order_type=intent.order_type,
                limit_price=intent.limit_price,
                reduce_only=intent.reduce_only,
                estimated_notional=notional,
                expires_at=now + timedelta(seconds=self._ttl),
            )
            self._tickets[ticket.ticket_id] = _TicketState(ticket, _intent_digest(intent))
            self._client_order_ids.add(intent.client_order_id)
            return ticket

    def confirm_order(
        self,
        ticket: OrderTicket,
        intent: OrderIntent,
        *,
        confirmation: str,
    ) -> ExecutionGrant:
        """Confirm the exact displayed order once; returns a grant, not an order result."""
        with self._lock:
            self._require_armed()
            if confirmation != self.ORDER_PHRASE:
                raise ExecutionBlocked("explicit per-order confirmation is required")
            state = self._tickets.get(ticket.ticket_id)
            if state is None or state.ticket != ticket:
                raise ExecutionBlocked("unknown or invalid order ticket")
            if state.confirmed:
                raise ExecutionBlocked("order ticket has already been confirmed")
            now = self._now()
            if now >= ticket.expires_at:
                del self._tickets[ticket.ticket_id]
                raise ExecutionBlocked("order ticket expired; generate a new quote")
            digest = _intent_digest(intent)
            if digest != state.digest:
                raise ExecutionBlocked("order details changed after review")
            grant = ExecutionGrant(
                ticket_id=ticket.ticket_id,
                nonce=secrets.token_urlsafe(32),
                expires_at=ticket.expires_at,
            )
            state.confirmed = True
            self._grants[grant.nonce] = _GrantState(grant, digest)
            return grant

    def consume_grant(self, grant: ExecutionGrant, intent: OrderIntent) -> None:
        """Validate and consume a grant once, immediately before broker submission.

        No broker adapter is implemented in this release. A future adapter must
        call this server-side method immediately before its single submit call.
        """
        with self._lock:
            self._require_armed()
            state = self._grants.get(grant.nonce)
            if state is None or state.grant != grant or state.consumed:
                raise ExecutionBlocked("invalid, unknown, or already-consumed execution grant")
            if self._now() >= grant.expires_at:
                del self._grants[grant.nonce]
                raise ExecutionBlocked("execution grant expired")
            if _intent_digest(intent) != state.digest:
                raise ExecutionBlocked("execution grant does not match order details")
            state.consumed = True

    def _require_armed(self) -> None:
        if self._kill_latched or self._mode is not ExecutionMode.LIVE_ARMED:
            raise ExecutionBlocked("live execution controller is not armed")
        if self._dry_run or not self._live_release_enabled:
            raise ExecutionBlocked("live execution capability is disabled")
