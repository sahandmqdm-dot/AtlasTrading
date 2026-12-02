from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.execution_control import (
    ExecutionBlocked,
    ExecutionMode,
    LiveExecutionController,
    LiveReadiness,
    OrderIntent,
)


def ready() -> LiveReadiness:
    return LiveReadiness(
        operator_authenticated=True,
        exchange_connected=True,
        account_readable=True,
        trade_permission=True,
        withdrawals_disabled=True,
        ip_allowlisted=True,
        account_eligible=True,
        risk_engine_healthy=True,
        market_data_fresh=True,
        clock_synchronized=True,
    )


def make_intent(client_order_id: str = "atlas-001") -> OrderIntent:
    return OrderIntent(
        symbol="BTCUSDT",
        side="BUY",
        quantity=Decimal("0.001"),
        order_type="LIMIT",
        limit_price=Decimal("60000"),
        client_order_id=client_order_id,
    )


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value += timedelta(seconds=seconds)


def armed_controller(clock: Clock | None = None) -> LiveExecutionController:
    controller = LiveExecutionController(
        dry_run=False,
        live_release_enabled=True,
        clock=clock or Clock(),
    )
    controller.arm_live(ready(), confirmation=controller.ARM_PHRASE)
    return controller


def ticket_for(
    controller: LiveExecutionController, intent: OrderIntent | None = None
):
    return controller.issue_order_ticket(
        intent or make_intent(),
        reference_price=Decimal("60000"),
        max_order_notional=Decimal("1000"),
        risk_approved=True,
    )


def test_safe_defaults_are_paper_and_cannot_arm() -> None:
    controller = LiveExecutionController()
    assert controller.status().mode is ExecutionMode.PAPER
    with pytest.raises(ExecutionBlocked, match="DRY_RUN"):
        controller.arm_live(ready(), confirmation=controller.ARM_PHRASE)


def test_release_capability_is_required_even_when_dry_run_is_off() -> None:
    controller = LiveExecutionController(dry_run=False)
    with pytest.raises(ExecutionBlocked, match="release"):
        controller.arm_live(ready(), confirmation=controller.ARM_PHRASE)


def test_all_readiness_checks_are_required() -> None:
    controller = LiveExecutionController(dry_run=False, live_release_enabled=True)
    incomplete = LiveReadiness(
        operator_authenticated=True,
        exchange_connected=True,
        account_readable=True,
        trade_permission=True,
        withdrawals_disabled=False,
        ip_allowlisted=True,
        account_eligible=True,
        risk_engine_healthy=True,
        market_data_fresh=True,
        clock_synchronized=True,
    )
    with pytest.raises(ExecutionBlocked, match="withdrawals_disabled"):
        controller.arm_live(incomplete, confirmation=controller.ARM_PHRASE)


def test_live_arming_requires_exact_operator_confirmation() -> None:
    controller = LiveExecutionController(dry_run=False, live_release_enabled=True)
    with pytest.raises(ExecutionBlocked, match="confirmation"):
        controller.arm_live(ready(), confirmation="yes")
    controller.arm_live(ready(), confirmation=controller.ARM_PHRASE)
    assert controller.status().mode is ExecutionMode.LIVE_ARMED


def test_order_ticket_is_review_only_and_requires_risk_approval() -> None:
    controller = armed_controller()
    with pytest.raises(ExecutionBlocked, match="risk engine"):
        controller.issue_order_ticket(
            make_intent(),
            reference_price=Decimal("60000"),
            max_order_notional=Decimal("1000"),
            risk_approved=False,
        )
    ticket = ticket_for(controller)
    assert ticket.estimated_notional == Decimal("60.000")
    assert controller.status().pending_tickets == 1


def test_order_notional_cap_is_enforced() -> None:
    controller = armed_controller()
    with pytest.raises(ExecutionBlocked, match="maximum"):
        controller.issue_order_ticket(
            make_intent(),
            reference_price=Decimal("60000"),
            max_order_notional=Decimal("50"),
            risk_approved=True,
        )


def test_order_confirmation_is_bound_to_exact_intent_and_one_time() -> None:
    controller = armed_controller()
    intent = make_intent()
    ticket = ticket_for(controller, intent)
    changed = OrderIntent(
        symbol="BTCUSDT",
        side="BUY",
        quantity=Decimal("0.002"),
        order_type="LIMIT",
        limit_price=Decimal("60000"),
        client_order_id="atlas-001",
    )
    with pytest.raises(ExecutionBlocked, match="changed"):
        controller.confirm_order(
            ticket, changed, confirmation=controller.ORDER_PHRASE
        )
    grant = controller.confirm_order(
        ticket, intent, confirmation=controller.ORDER_PHRASE
    )
    with pytest.raises(ExecutionBlocked, match="already been confirmed"):
        controller.confirm_order(
            ticket, intent, confirmation=controller.ORDER_PHRASE
        )
    controller.consume_grant(grant, intent)
    with pytest.raises(ExecutionBlocked, match="already-consumed"):
        controller.consume_grant(grant, intent)


def test_expired_ticket_cannot_be_confirmed() -> None:
    clock = Clock()
    controller = armed_controller(clock)
    ticket = ticket_for(controller)
    clock.advance(21)
    with pytest.raises(ExecutionBlocked, match="expired"):
        controller.confirm_order(
            ticket, make_intent(), confirmation=controller.ORDER_PHRASE
        )


def test_kill_switch_invalidates_tickets_and_blocks_arming() -> None:
    controller = armed_controller()
    ticket = ticket_for(controller)
    controller.emergency_stop("operator pressed emergency stop")
    assert controller.status().mode is ExecutionMode.HALTED
    assert controller.status().kill_switch_latched
    with pytest.raises(ExecutionBlocked):
        controller.confirm_order(
            ticket, make_intent(), confirmation=controller.ORDER_PHRASE
        )
    with pytest.raises(ExecutionBlocked, match="latched"):
        controller.arm_live(ready(), confirmation=controller.ARM_PHRASE)


def test_reset_kill_switch_only_returns_to_disarmed() -> None:
    controller = armed_controller()
    controller.emergency_stop("test")
    with pytest.raises(ExecutionBlocked, match="confirmation"):
        controller.reset_kill_switch(confirmation="reset")
    controller.reset_kill_switch(confirmation=controller.RESET_PHRASE)
    assert controller.status().mode is ExecutionMode.LIVE_DISARMED
    assert not controller.status().kill_switch_latched
    with pytest.raises(ExecutionBlocked, match="not armed"):
        ticket_for(controller)


def test_disarm_invalidates_pending_tickets() -> None:
    controller = armed_controller()
    ticket = ticket_for(controller)
    controller.disarm()
    assert controller.status().mode is ExecutionMode.LIVE_DISARMED
    with pytest.raises(ExecutionBlocked, match="not armed"):
        controller.confirm_order(
            ticket, make_intent(), confirmation=controller.ORDER_PHRASE
        )


def test_duplicate_client_order_id_is_rejected() -> None:
    controller = armed_controller()
    ticket_for(controller)
    with pytest.raises(ExecutionBlocked, match="duplicate"):
        ticket_for(controller)


def test_market_order_rejects_limit_price() -> None:
    with pytest.raises(ValueError, match="must not include"):
        OrderIntent(
            symbol="BTCUSDT",
            side="BUY",
            quantity=Decimal("0.001"),
            order_type="MARKET",
            client_order_id="market-1",
            limit_price=Decimal("60000"),
        )


def test_paper_kill_switch_reset_returns_to_paper_not_live_disarmed() -> None:
    controller = LiveExecutionController()
    controller.emergency_stop("paper-mode emergency stop")
    controller.reset_kill_switch(confirmation=controller.RESET_PHRASE)
    assert controller.status().mode is ExecutionMode.PAPER
    assert controller.status().dry_run is True
