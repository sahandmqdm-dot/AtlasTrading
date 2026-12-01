from decimal import Decimal as D
import pytest
from atlas.risk.kernel import size_position, check_portfolio_risk

def test_sizing_respects_risk_budget_and_notional_cap():
    p=size_position(equity=D("10000"),entry=D("100"),stop=D("95"))
    assert p.approved and p.quantity>0 and p.risk_amount<=D("50")
    assert p.notional<=D("4000")

def test_equal_stop_is_rejected():
    p=size_position(equity=D("1000"),entry=D("100"),stop=D("100"))
    assert not p.approved

def test_bad_risk_fraction_rejected():
    with pytest.raises(ValueError):
        size_position(equity=D("1000"),entry=D("100"),stop=D("95"),risk_fraction=D("0.03"))

def test_portfolio_budget_blocks_overallocation():
    r=check_portfolio_risk(equity=D("1000"),existing_risk=D("20"),proposed_risk=D("20"))
    assert not r.approved

def test_drawdown_halt():
    r=check_portfolio_risk(equity=D("1000"),existing_risk=D("0"),proposed_risk=D("1"),current_drawdown_fraction=D("0.15"))
    assert not r.approved
