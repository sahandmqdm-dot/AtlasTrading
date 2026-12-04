from datetime import datetime, timezone, timedelta
from atlas.research.paper_equity import calculate_paper_equity
from atlas.trading.ledger import PaperLedger
from atlas.trading.models import Direction, RiskParameters


def test_equity_includes_fresh_mark_to_market_and_fees(tmp_path):
    db=tmp_path/'paper.sqlite'; now=datetime(2026,1,1,12,tzinfo=timezone.utc)
    ledger=PaperLedger(db,RiskParameters(fee_rate=0.001))
    try:
        ledger.open_position(symbol='ETHUSDT',timeframe='5m',direction=Direction.LONG,price=100,stop_loss=90,take_profit=120,timestamp=now-timedelta(minutes=1))
        qty=ledger.open_positions()[0].quantity
        report=calculate_paper_equity(db,starting_equity=1000,marks={'ETHUSDT':{'price':110,'timestamp':now}},fee_rate=0.001,max_mark_age_seconds=60,now=now)
        expected=(110-100)*qty-(100+110)*qty*0.001
        assert report['status']=='AVAILABLE' and report['open_positions']==1
        assert abs(report['unrealized_net_pnl_estimated']-expected)<1e-7
        assert abs(report['equity_estimate']-(1000+expected))<1e-7
        assert report['execution_enabled'] is False
    finally: ledger.close()


def test_equity_fails_closed_for_missing_or_stale_mark(tmp_path):
    db=tmp_path/'paper.sqlite'; now=datetime.now(timezone.utc)
    ledger=PaperLedger(db,RiskParameters())
    try:
        ledger.open_position(symbol='BTCUSDT',timeframe='5m',direction=Direction.SHORT,price=100,stop_loss=110,take_profit=90)
        missing=calculate_paper_equity(db,starting_equity=1000,marks={},now=now)
        stale=calculate_paper_equity(db,starting_equity=1000,marks={'BTCUSDT':{'price':95,'timestamp':(now-timedelta(hours=1)).isoformat()}},now=now)
        assert missing['status']=='UNAVAILABLE' and stale['status']=='UNAVAILABLE'
    finally: ledger.close()


def test_equity_input_validation(tmp_path):
    for capital in (0,-1,float('nan'),True):
        try: calculate_paper_equity(tmp_path/'none',starting_equity=capital,marks={})
        except ValueError: pass
        else: raise AssertionError('invalid capital accepted')
