from datetime import datetime, timezone, timedelta
from atlas.agents.fleet_router import BotProfile, CentralSignal, CentralSignalRouter, Direction
from atlas.agents.paper_fleet_coordinator import PaperFleetCoordinator
from atlas.trading.bot_ledger import BotLedger
from atlas.trading.kill_switch import PersistentKillSwitch


def build(now):
    router = CentralSignalRouter(max_signal_age_seconds=90)
    router.register(BotProfile("bot_a", "trend", ("BTC",), ("5m",), 0.6, True))
    router.register(BotProfile("bot_b", "meanrev", ("BTC",), ("5m",), 0.7, True))
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    coordinator = PaperFleetCoordinator(router, ledger)
    signal = CentralSignal("signal-01", "BTC", "5m", Direction.LONG, 0.8,
                          now, "test-source", True)
    return coordinator, ledger, signal


def test_routes_eligible_bots_and_opens_isolated_paper_positions():
    now = datetime.now(timezone.utc)
    c, ledger, signal = build(now)
    try:
        result = c.process(signal, price=100, quantities={"bot_a": 1, "bot_b": 2},
                          risk_budgets={"bot_a": 5, "bot_b": 10}, stop_distance_pct=1, now=now)
        assert len(result.opened) == 2
        assert len(ledger.open_positions()) == 2
        assert {x["bot_id"] for x in ledger.open_positions()} == {"bot_a", "bot_b"}
        assert result.risk_report.allowed
    finally:
        ledger.close()


def test_fleet_risk_blocks_all_proposals_atomically():
    now = datetime.now(timezone.utc)
    router = CentralSignalRouter()
    router.register(BotProfile("bot_a", "trend", ("BTC",), ("5m",), 0.6, True))
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    c = PaperFleetCoordinator(router, ledger, max_gross_notional=50)
    signal = CentralSignal("sig-big", "BTC", "5m", Direction.LONG, .9, now, "src", True)
    try:
        result = c.process(signal, price=100, quantities={"bot_a": 1},
                          risk_budgets={"bot_a": 5}, stop_distance_pct=1, now=now)
        assert not result.opened
        assert result.blocked_reason
        assert not ledger.open_positions()
    finally:
        ledger.close()


def test_stale_signal_is_blocked_and_no_positions_created():
    now = datetime.now(timezone.utc)
    c, ledger, signal = build(now)
    old = CentralSignal("stale", "BTC", "5m", Direction.SHORT, .9,
                       now - timedelta(seconds=500), "test", True)
    try:
        result = c.process(old, price=100, quantities={"bot_a": 1, "bot_b": 1},
                          risk_budgets={"bot_a": 5, "bot_b": 5}, stop_distance_pct=1, now=now)
        assert not result.opened
        assert all(d.status == "BLOCKED" for d in result.deliveries)
    finally:
        ledger.close()


def test_fleet_blocks_new_paper_allocations_when_existing_marks_are_stale():
    now = datetime.now(timezone.utc)
    c, ledger, signal = build(now)
    try:
        opened = c.process(signal, price=100, quantities={"bot_a": 1},
                           risk_budgets={"bot_a": 5}, stop_distance_pct=1, now=now)
        assert opened.opened
        ledger.db.execute("UPDATE bot_positions SET mark_updated_at=?",
                          ((now - timedelta(minutes=10)).isoformat(),))
        later = now + timedelta(minutes=10)
        second = CentralSignal("signal-02", "BTC", "5m", Direction.SHORT, .8,
                              later, "test-source", True)
        result = c.process(second, price=99, quantities={"bot_a": 1, "bot_b": 1},
                          risk_budgets={"bot_a": 5, "bot_b": 5}, stop_distance_pct=1, now=later)
        assert result.opened == ()
        assert result.blocked_reason == "STALE_OR_MISSING_MARKS:1"
        assert len(ledger.open_positions()) == 1
    finally:
        ledger.close()



def test_fleet_rejects_naive_clock():
    now = datetime.now(timezone.utc)
    c, ledger, signal = build(now)
    try:
        import pytest
        with pytest.raises(ValueError, match="timezone-aware"):
            c.process(signal, price=100, quantities={"bot_a": 1},
                      risk_budgets={"bot_a": 5}, stop_distance_pct=1,
                      now=datetime(2026, 1, 1))
    finally:
        ledger.close()


def test_fleet_risk_uses_current_mark_and_actual_existing_stop_distance():
    now = datetime.now(timezone.utc)
    c, ledger, signal = build(now)
    try:
        opened = c.process(signal, price=100, quantities={"bot_a": 1},
                           risk_budgets={"bot_a": 5}, stop_distance_pct=1, now=now)
        assert opened.opened
        # Mark remains fresh but is no longer equal to entry, so risk must revalue.
        ledger.update_mark(symbol="BTC", mark_price=105, timestamp=now + timedelta(seconds=1))
        later = now + timedelta(seconds=2)
        next_signal = CentralSignal("signal-03", "BTC", "5m", Direction.SHORT, .8,
                                  later, "test-source", True)
        result = c.process(next_signal, price=105, quantities={"bot_b": 1},
                          risk_budgets={"bot_b": 10}, stop_distance_pct=1, now=later)
        assert result.risk_report is not None
        # 1 unit, mark 105, existing stop 99 => ~5.71 quote risk (not the old 1% estimate).
        assert result.risk_report.total_risk_at_stops >= 5.7
        assert result.risk_report.gross_notional >= 205
    finally:
        ledger.close()


def test_fleet_kill_switch_blocks_all_new_allocations_before_routing(tmp_path):
    now = datetime.now(timezone.utc)
    router = CentralSignalRouter()
    router.register(BotProfile("bot_a", "trend", ("BTC",), ("5m",), 0.6, True))
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    switch = PersistentKillSwitch(tmp_path / "fleet-kill.sqlite3")
    switch.trip("test emergency stop")
    coordinator = PaperFleetCoordinator(router, ledger, kill_switch=switch)
    signal = CentralSignal("sig-stop", "BTC", "5m", Direction.LONG, .9, now, "src", True)
    try:
        result = coordinator.process(signal, price=100, quantities={"bot_a": 1},
                                     risk_budgets={"bot_a": 5}, stop_distance_pct=1, now=now)
        assert result.opened == ()
        assert result.blocked_reason.startswith("KILL_SWITCH_TRIPPED")
        assert result.deliveries == ()
        assert ledger.open_positions() == []
    finally:
        ledger.close()


def test_fleet_unreadable_kill_switch_store_fails_closed(tmp_path):
    now = datetime.now(timezone.utc)
    router = CentralSignalRouter()
    router.register(BotProfile("bot_a", "trend", ("BTC",), ("5m",), 0.6, True))
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    broken_path = tmp_path / "not-a-database"
    broken_path.mkdir()
    switch = PersistentKillSwitch(broken_path)
    coordinator = PaperFleetCoordinator(router, ledger, kill_switch=switch)
    signal = CentralSignal("sig-unknown", "BTC", "5m", Direction.LONG, .9, now, "src", True)
    try:
        result = coordinator.process(signal, price=100, quantities={"bot_a": 1},
                                     risk_budgets={"bot_a": 5}, stop_distance_pct=1, now=now)
        assert result.opened == ()
        assert result.blocked_reason.startswith("KILL_SWITCH_TRIPPED")
        assert ledger.open_positions() == []
    finally:
        ledger.close()


def test_fleet_rechecks_kill_switch_immediately_before_atomic_open():
    now = datetime.now(timezone.utc)
    router = CentralSignalRouter()
    router.register(BotProfile("bot_a", "trend", ("BTC",), ("5m",), 0.6, True))
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)

    from contextlib import contextmanager
    from atlas.trading.kill_switch import KillSwitchState
    class TripsDuringPreflight:
        def __init__(self):
            self.checks = 0
        def is_tripped(self):
            self.checks += 1
            return False
        @contextmanager
        def entry_guard(self):
            self.checks += 1
            yield KillSwitchState(True, "tripped during preflight", None)

    switch = TripsDuringPreflight()
    coordinator = PaperFleetCoordinator(router, ledger, kill_switch=switch)
    signal = CentralSignal("sig-race", "BTC", "5m", Direction.LONG, .9, now, "src", True)
    try:
        result = coordinator.process(signal, price=100, quantities={"bot_a": 1},
                                     risk_budgets={"bot_a": 5}, stop_distance_pct=1, now=now)
        assert result.opened == ()
        assert result.blocked_reason.startswith("KILL_SWITCH_TRIPPED_ATOMIC_GATE")
        assert switch.checks == 2
        assert ledger.open_positions() == []
    finally:
        ledger.close()
