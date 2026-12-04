import pytest
from atlas.trading.multi_bot_risk import BotAllocation, assess_multi_bot_risk

def a(bot, symbol, direction, notional, budget=20, stop=2):
    return BotAllocation(bot, symbol, direction, notional, budget, stop)

def test_aggregates_bot_and_symbol_concentration():
    r=assess_multi_bot_risk([a('trend','BTCUSDT','LONG',200),a('breakout','BTCUSDT','LONG',200)], max_gross_notional=1000,max_symbol_notional=350)
    assert not r.allowed
    assert r.gross_notional == 400
    assert dict(r.per_symbol_notional)['BTCUSDT'] == 400
    assert 'symbol concentration limit exceeded: BTCUSDT' in r.reasons

def test_stop_risk_budget_vetoes_and_total_risk_reported():
    r=assess_multi_bot_risk([a('trend','BTCUSDT','LONG',200,budget=3,stop=2)], max_total_stop_risk=5)
    assert not r.allowed
    assert r.total_risk_at_stops == 4
    assert any('allocation budget' in x for x in r.reasons)

def test_directional_net_exposure_can_offset_but_gross_remains():
    r=assess_multi_bot_risk([a('a','BTCUSDT','LONG',250),a('b','ETHUSDT','SHORT',200)], max_gross_notional=600, max_net_directional_notional=100)
    assert r.allowed
    assert r.gross_notional == 450
    assert r.net_directional_notional == 50

def test_invalid_inputs_fail_closed():
    report = assess_multi_bot_risk([a('x','BTCUSDT','LONG',100,budget=1,stop=2)])
    assert not report.allowed and any('allocation budget' in reason for reason in report.reasons)
    with pytest.raises(ValueError):
        assess_multi_bot_risk([], max_gross_notional=float('nan'))
