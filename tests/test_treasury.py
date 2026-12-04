from datetime import UTC, datetime, timedelta
from decimal import Decimal
import pytest
from atlas.treasury import AccountSnapshot, BotAllocation, PositionSnapshot, build_shared_treasury

def acct(**kw):
    x=dict(exchange="bybit",account_id="primary",currency="USDT",wallet_balance=1000,equity=1010,
        available_balance=800,used_margin=210,unrealized_pnl=10,realized_pnl=25,
        withdrawable_balance=790,fees_paid=2.5,funding_paid=-0.75,timestamp=datetime.now(UTC).isoformat())
    x.update(kw); return AccountSnapshot.from_mapping(x)

def test_shared_bot_attribution_and_reconciliation():
    p=PositionSnapshot.from_mapping(dict(position_id="p1",symbol="BTCUSDT",side="LONG",
        quantity="0.01",entry_price=100000,mark_price=101000,unrealized_pnl=10,
        margin_used=200,entry_fee=".2",estimated_exit_fee=".2",funding_paid=".1",bot_id="btc"))
    r=build_shared_treasury(acct(),[p],[BotAllocation.from_mapping(dict(bot_id="btc",allocated_capital=400))],{"btc":25})
    assert r["status"]=="RECONCILED" and r["equity"]=="1010"
    assert r["unallocated_wallet"]=="600"
    assert r["fees_paid"]=="2.5" and r["funding_paid"]=="-0.75"
    assert Decimal(r["bots"][0]["unrealized_net_pnl"])==Decimal("9.5")
    assert r["bots"][0]["equity"]=="434.5"
    assert r["bots"][0]["fees_paid_and_estimated"]=="0.4"
    assert r["bots"][0]["funding_paid_net"]=="0.1"

def test_stale_and_unassigned_are_flagged():
    p=PositionSnapshot.from_mapping(dict(position_id="p",symbol="BTC",side="SHORT",quantity=1,
        entry_price=100,mark_price=90,unrealized_pnl=10,margin_used=20))
    old=datetime.now(UTC)-timedelta(minutes=5)
    r=build_shared_treasury(acct(timestamp=old.isoformat()),[p],
        [BotAllocation.from_mapping(dict(bot_id="alpha",allocated_capital=100))])
    assert r["status"]=="STALE" and r["unassigned_positions"]==1

@pytest.mark.parametrize("bad",[True,None,"NaN","Infinity","invalid"])
def test_reject_non_finite_wallet(bad):
    with pytest.raises(ValueError):
        acct(wallet_balance=bad)

def test_allocations_cannot_exceed_wallet():
    with pytest.raises(ValueError,match="exceed"):
        build_shared_treasury(acct(),[],[BotAllocation.from_mapping(dict(bot_id="a",allocated_capital=600)),
            BotAllocation.from_mapping(dict(bot_id="b",allocated_capital=500))])

def test_duplicate_position_id_rejected():
    p=PositionSnapshot.from_mapping(dict(position_id="p",symbol="BTC",side="LONG",quantity=1,
        entry_price=100,mark_price=100,unrealized_pnl=0,margin_used=10))
    with pytest.raises(ValueError,match="duplicate"):
        build_shared_treasury(acct(),[p,p],[])
