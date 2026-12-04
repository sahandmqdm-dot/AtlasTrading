"""Read-only mark-to-market equity analytics for the simulated paper ledger."""
from __future__ import annotations
import sqlite3
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path


def calculate_paper_equity(path, *, starting_equity, marks, fee_rate=0.0005,
                           max_mark_age_seconds=30, now=None) -> dict:
    """Calculate paper equity from closed net PnL and fresh supplied marks.

    marks: {SYMBOL: {"price": positive float, "timestamp": aware ISO/datetime}}.
    Open-position net PnL reserves estimated round-trip fees using fee_rate.
    Missing/stale marks fail closed; this function never fetches market data.
    """
    def finite_positive(value, name):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)) or value <= 0:
            raise ValueError(f'{name} must be finite and positive')
        return float(value)
    capital = finite_positive(starting_equity, 'starting_equity')
    if isinstance(fee_rate, bool) or not isinstance(fee_rate, (int,float)) or not isfinite(float(fee_rate)) or not 0 <= fee_rate < 0.1:
        raise ValueError('fee_rate must be finite in [0, 0.1)')
    if isinstance(max_mark_age_seconds, bool) or not isinstance(max_mark_age_seconds, int) or max_mark_age_seconds < 1:
        raise ValueError('max_mark_age_seconds must be a positive integer')
    if not isinstance(marks, dict): raise ValueError('marks must be a symbol mapping')
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None: raise ValueError('now must be timezone-aware')
    current = current.astimezone(timezone.utc)
    db_path=Path(path)
    if not db_path.is_file(): return {'status':'UNAVAILABLE','reason':'Paper ledger database not found','advisory_only':True,'execution_enabled':False}
    try:
        conn=sqlite3.connect(f'file:{db_path.resolve()}?mode=ro',uri=True,timeout=2)
        conn.row_factory=sqlite3.Row
        closed=conn.execute("SELECT COALESCE(SUM(pnl),0) pnl FROM paper_positions WHERE status='CLOSED'").fetchone()['pnl']
        opened=conn.execute("SELECT id,symbol,direction,quantity,entry_price FROM paper_positions WHERE status='OPEN' ORDER BY id").fetchall()
        conn.close()
        positions=[]; unrealized=0.0; gross_exposure=0.0; oldest_age=0.0
        for row in opened:
            symbol=row['symbol']; quote=marks.get(symbol)
            if not isinstance(quote,dict): raise ValueError(f'missing mark for open symbol {symbol}')
            price=finite_positive(quote.get('price'),'mark price')
            raw_ts=quote.get('timestamp')
            stamp=datetime.fromisoformat(raw_ts.replace('Z','+00:00')) if isinstance(raw_ts,str) else raw_ts
            if not isinstance(stamp,datetime) or stamp.tzinfo is None or stamp.utcoffset() is None: raise ValueError(f'invalid mark timestamp for {symbol}')
            age=(current-stamp.astimezone(timezone.utc)).total_seconds()
            if age < -5 or age > max_mark_age_seconds: raise ValueError(f'stale or future-dated mark for {symbol}')
            qty=float(row['quantity']); entry=float(row['entry_price'])
            direction=1.0 if row['direction']=='LONG' else -1.0
            gross=(price-entry)*qty*direction
            estimated_fees=(entry+price)*qty*float(fee_rate)
            net=gross-estimated_fees
            unrealized+=net; gross_exposure+=price*qty; oldest_age=max(oldest_age,age)
            positions.append({'position_id':int(row['id']),'symbol':symbol,'mark_price':price,'gross_unrealized_pnl':round(gross,8),'estimated_round_trip_fees':round(estimated_fees,8),'net_unrealized_pnl':round(net,8),'mark_age_seconds':round(age,3)})
        realized=float(closed or 0); equity=capital+realized+unrealized
        if equity <= 0: status='CAPITAL_DEPLETED'
        else: status='AVAILABLE'
        return {'status':status,'starting_equity':capital,'realized_net_pnl':realized,'unrealized_net_pnl_estimated':round(unrealized,8),'equity_estimate':round(equity,8),'return_pct':round((equity/capital-1)*100,6),'open_positions':len(opened),'gross_open_exposure':round(gross_exposure,8),'positions':positions,'marks_fresh':True,'oldest_mark_age_seconds':round(oldest_age,3),'fee_rate_assumption':float(fee_rate),'scope':'paper ledger only; open PnL uses supplied marks and estimated round-trip fees; excludes funding, slippage, liquidation and external cash flows','advisory_only':True,'execution_enabled':False}
    except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError) as exc:
        return {'status':'UNAVAILABLE','reason':str(exc),'advisory_only':True,'execution_enabled':False,'marks_fresh':False}
