from datetime import datetime, timezone, timedelta
from atlas.agents.fleet_router import BotProfile, CentralSignal, CentralSignalRouter, Direction
from atlas.agents.paper_fleet_coordinator import PaperFleetCoordinator
from atlas.trading.bot_ledger import BotLedger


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
