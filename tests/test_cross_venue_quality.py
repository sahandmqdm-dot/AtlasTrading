from datetime import datetime, timezone, timedelta
import pytest
from atlas.market_data.cross_venue import compare_linear_marks, CrossVenueDataError

NOW=datetime(2026,12,2,20,0,tzinfo=timezone.utc)
def row(source, price='100', ts=NOW):
    return {'source':source,'symbol':'BTCUSDT','market_type':'linear','quote':'USDT','mark_price':price,'timestamp':ts.isoformat()}

def test_comparable_cross_venue_marks_are_diagnostic_only():
    result=compare_linear_marks(row('bybit'),row('bitget','100.1'),now=NOW)
    assert result['status']=='COMPARABLE_DIAGNOSTIC_ONLY'
    assert result['signal_transferable'] is False
    assert result['divergence_bps']>0

def test_stale_mark_is_blocked():
    result=compare_linear_marks(row('bybit',ts=NOW-timedelta(seconds=20)),row('bitget'),now=NOW)
    assert result['status']=='BLOCKED_STALE_MARK'

def test_timestamp_skew_is_blocked():
    result=compare_linear_marks(row('bybit'),row('bitget',ts=NOW-timedelta(seconds=8)),now=NOW)
    assert result['status']=='BLOCKED_TIMESTAMP_SKEW'

@pytest.mark.parametrize('left,right',[
    (row('bybit'),row('bybit','100.1')),
    (row('bybit'),{**row('bitget'),'symbol':'ETHUSDT'}),
    (row('bybit'),{**row('bitget'),'quote':'USDC'}),
    (row('bybit'),{**row('bitget'),'market_type':'spot'}),
])
def test_invalid_comparison_is_rejected(left,right):
    with pytest.raises(CrossVenueDataError): compare_linear_marks(left,right,now=NOW)

def test_future_timestamp_rejected():
    with pytest.raises(CrossVenueDataError):
        compare_linear_marks(row('bybit'),row('bitget',ts=NOW+timedelta(seconds=10)),now=NOW)
