from datetime import datetime, timezone
from atlas.research.paper_ledger_snapshot import read_paper_ledger_snapshot
from atlas.trading.ledger import PaperLedger
from atlas.trading.models import Direction, RiskParameters


def test_missing_ledger_fail_closed(tmp_path):
    report=read_paper_ledger_snapshot(tmp_path/'missing.sqlite')
    assert report['status']=='UNAVAILABLE' and report['advisory_only'] is True


def test_read_only_snapshot_real_paper_ledger_and_curve(tmp_path):
    db=tmp_path/'paper.sqlite'; ledger=PaperLedger(db,RiskParameters())
    try:
        ledger.open_position(symbol='ETHUSDT',timeframe='5m',direction=Direction.LONG,price=100,stop_loss=90,take_profit=120,
            timestamp=datetime(2026,1,1,12,tzinfo=timezone.utc))
        ledger.close_position('ETHUSDT',exit_price=110,timestamp=datetime(2026,1,1,13,tzinfo=timezone.utc))
        ledger.open_position(symbol='BTCUSDT',timeframe='5m',direction=Direction.LONG,price=100,stop_loss=90,take_profit=120,
            timestamp=datetime(2026,1,2,12,tzinfo=timezone.utc))
        ledger.close_position('BTCUSDT',exit_price=95,timestamp=datetime(2026,1,2,13,tzinfo=timezone.utc))
        snap=read_paper_ledger_snapshot(db)
        assert snap['status']=='AVAILABLE' and snap['closed_trades']==2 and snap['open_positions']==0
        assert snap['win_rate_pct']==50 and snap['realized_pnl']>0
        assert len(snap['realized_pnl_curve'])==2 and snap['max_consecutive_losses']==1
        assert snap['worst_daily_realized_pnl']<0 and snap['execution_enabled'] is False
        eq=read_paper_ledger_snapshot(db,starting_equity=1000)
        assert eq['max_drawdown_pct_on_realized_equity']>0
        assert 'excludes open-position mark-to-market' in eq['drawdown_pct_scope']
        assert eq['daily_realized_loss_pct_on_starting_equity']['2026-01-02'] < 0
        assert eq['daily_realized_loss_pct_on_starting_equity']['2026-01-01'] > 0
    finally: ledger.close()


def test_starting_equity_validation(tmp_path):
    for value in (0,-1,float('nan'),True,'100'):
        try: read_paper_ledger_snapshot(tmp_path/'missing.sqlite',starting_equity=value)
        except ValueError: pass
        else: raise AssertionError('bad starting equity should fail validation')
