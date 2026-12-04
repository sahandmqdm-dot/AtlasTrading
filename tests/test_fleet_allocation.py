from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import pytest

from atlas.agents.fleet_allocation import BotAllocationPolicy, FleetAllocationBook
from atlas.agents.fleet_router import BotProfile, Direction


def book():
    return FleetAllocationBook(
        policies=(
            BotAllocationPolicy("bot_a", 0.4, 500.0, 400.0, 4.0),
            BotAllocationPolicy("bot_b", 0.3, 400.0, 300.0, 3.0),
        ),
        max_total_notional_quote=600.0,
        max_total_risk_quote=6.0,
    )


def decision():
    now = datetime.now(UTC)
    return SimpleNamespace(
        status="PAPER_CANDIDATE", symbol="BTCUSDT", timeframe="15m",
        direction="LONG", evidence_strength_score=0.9,
        entry=100.0, quantity=10.0, notional=1000.0, risk_quote=20.0,
        generated_at=now, expires_at=now + timedelta(minutes=15),
    )


def profiles():
    return (
        BotProfile("bot_a", "trend", ("BTCUSDT",), ("15m",), 0.6, True, (Direction.LONG,)),
        BotProfile("bot_b", "breakout", ("BTCUSDT",), ("15m",), 0.8, True, (Direction.LONG,)),
        BotProfile("bot_c", "mean_reversion", ("BTCUSDT",), ("15m",), 0.6, False),
    )


def test_allocation_is_bounded_by_bot_and_fleet_caps():
    result = book().allocate(decision(), profiles())
    assert {row.bot_id for row in result} == {"bot_a", "bot_b"}
    assert sum(row.notional_quote for row in result) <= 600.0 + 1e-9
    assert sum(row.risk_budget_quote for row in result) <= 6.0 + 1e-9
    assert all(row.quantity > 0 for row in result)
    assert all(row.notional_quote <= 400.0 for row in result if row.bot_id == "bot_a")
    assert all(row.notional_quote <= 300.0 for row in result if row.bot_id == "bot_b")


def test_disabled_and_ineligible_bots_are_excluded():
    d = decision()
    d.direction = "SHORT"
    result = book().allocate(d, profiles())
    assert result == ()


def test_allocation_never_increases_chief_approved_size():
    result = book().allocate(decision(), profiles())
    assert sum(row.quantity for row in result) <= decision().quantity + 1e-9
    assert sum(row.notional_quote for row in result) <= decision().notional + 1e-9


def test_rejects_overallocated_policy_weights():
    with pytest.raises(ValueError, match="cannot exceed 1.0"):
        FleetAllocationBook(
            (BotAllocationPolicy("bot_a", 0.7, 100, 100, 10),
             BotAllocationPolicy("bot_b", 0.4, 100, 100, 10)),
            200, 20,
        )


def test_rejects_invalid_policy_caps():
    with pytest.raises(ValueError):
        BotAllocationPolicy("bot_a", 0.5, 150, 100, 101)


def test_config_round_trip_is_atomic_and_validated(tmp_path):
    path = tmp_path / "runtime" / "bot_allocations.json"
    original = book()
    original.save(path)
    restored = FleetAllocationBook.load(path)
    assert restored == original


def test_config_rejects_unknown_keys(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"version":1,"max_total_notional_quote":100,"max_total_risk_quote":10,"bots":[],"live":true}')
    with pytest.raises(ValueError, match="invalid root keys"):
        FleetAllocationBook.load(path)


def test_no_allocation_without_eligible_profiles():
    assert book().allocate(decision(), ()) == ()



def test_allocation_book_rejects_non_usdt_quote_currency():
    with pytest.raises(ValueError, match="only USDT"):
        FleetAllocationBook((), 100, 10, quote_asset="IRR")
