import pytest
from atlas.trading.market_structure import confirmed_swings,classify_structure,analyze_market_structure


def test_confirmed_swings_only_after_right_bars():
    h=[2,3,5,4,3,4,6,4,3]; l=[1,2,3,2,1,2,3,2,1]; c=[1.5,2.5,4,3,2,3,5,3,2]
    swings=confirmed_swings(h,l,c,left=1,right=1)
    assert any(x["type"]=="HIGH" and x["index"]==2 for x in swings)
    assert any(x["type"]=="LOW" and x["index"]==4 for x in swings)


def test_structure_classification_bull_and_bear():
    bull=[{"type":"HIGH","price":10},{"type":"LOW","price":5},{"type":"HIGH","price":12},{"type":"LOW","price":6}]
    bear=[{"type":"HIGH","price":12},{"type":"LOW","price":6},{"type":"HIGH","price":10},{"type":"LOW","price":4}]
    assert classify_structure(bull)=="BULLISH_HH_HL"
    assert classify_structure(bear)=="BEARISH_LH_LL"


def test_invalid_arrays_rejected():
    with pytest.raises(ValueError): confirmed_swings([2,3],[1],[1,2])
