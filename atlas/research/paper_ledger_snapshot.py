"""Read-only paper ledger analytics. Never invent starting equity or live account state."""
from __future__ import annotations
import sqlite3
from math import isfinite
from datetime import datetime, timezone
from pathlib import Path



def _timestamp(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError('ledger timestamp must be timezone aware')
    return dt.astimezone(timezone.utc)



def read_paper_ledger_snapshot(path='runtime/paper_ledger.sqlite3', *, starting_equity=None) -> dict:
    """Compute closed-trade stats, realized PnL curve, daily realized losses and streaks.

    Drawdown percentages are withheld unless caller supplies a validated starting equity.
    Open-position unrealized PnL is not estimated because no current mark is passed.
    """
    if starting_equity is not None and (isinstance(starting_equity, bool) or not isinstance(starting_equity,(int,float)) or not isfinite(float(starting_equity)) or starting_equity<=0):
        raise ValueError('starting_equity must be positive finite numeric')
    db_path=Path(path)
    if not db_path.is_file():
        return {'status':'UNAVAILABLE','reason':'Paper ledger database not found','advisory_only':True}
    try:
        conn=sqlite3.connect(f'file:{db_path.resolve()}?mode=ro',uri=True,timeout=2)
        conn.row_factory=sqlite3.Row
        tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'paper_positions' not in tables:
            conn.close(); return {'status':'UNAVAILABLE','reason':'Paper positions table missing','advisory_only':True}
        summary=conn.execute("""SELECT COUNT(*) closed_count,COALESCE(SUM(pnl),0) realized_pnl,
          COALESCE(SUM(fees),0) fees,SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END) wins
          FROM paper_positions WHERE status='CLOSED'""").fetchone()
        open_count=conn.execute("SELECT COUNT(*) FROM paper_positions WHERE status='OPEN'").fetchone()[0]
        total=conn.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0]
        rows=conn.execute("SELECT id,closed_at,pnl,fees FROM paper_positions WHERE status='CLOSED' ORDER BY closed_at,id").fetchall()
        conn.close()
        n=int(summary['closed_count'] or 0); wins=int(summary['wins'] or 0)
        curve=[]; daily={}; peak_pnl=0.0; cumulative=0.0; max_dd_abs=0.0; streak=0; max_streak=0
        for row in rows:
            if row['closed_at'] is None or row['pnl'] is None: continue
            ts=_timestamp(row['closed_at']); pnl=float(row['pnl']); cumulative+=pnl
            peak_pnl=max(peak_pnl,cumulative); dd=peak_pnl-cumulative; max_dd_abs=max(max_dd_abs,dd)
            day=ts.date().isoformat(); daily[day]=daily.get(day,0.0)+pnl
            streak=streak+1 if pnl<0 else 0; max_streak=max(max_streak,streak)
            curve.append({'position_id':int(row['id']),'closed_at':ts.isoformat(),'trade_pnl':pnl,'cumulative_realized_pnl':round(cumulative,8),'drawdown_from_realized_peak':round(dd,8)})
        worst_daily=min(daily.values(),default=0.0)
        daily_pct_on_starting_equity={}
        if starting_equity is not None:
            daily_pct_on_starting_equity={k:round(v/float(starting_equity)*100,8) for k,v in sorted(daily.items())}
        result={'status':'AVAILABLE','closed_trades':n,'open_positions':int(open_count),'total_positions':int(total),
          'wins':wins,'win_rate_pct':round(wins/n*100,2) if n else None,'realized_pnl':float(summary['realized_pnl'] or 0),
          'fees':float(summary['fees'] or 0),'equity_curve_basis':'cumulative realized PnL; starting equity is unknown',
          'realized_pnl_curve':curve,'max_drawdown_realized_abs':round(max_dd_abs,8),
          'daily_realized_pnl':{k:round(v,8) for k,v in sorted(daily.items())},'worst_daily_realized_pnl':round(worst_daily,8),
          'daily_realized_loss_pct_on_starting_equity':daily_pct_on_starting_equity,
          'daily_pct_scope':'closed-trade realized PnL only; requires starting equity reference; open positions excluded',
          'current_consecutive_losses':streak,'max_consecutive_losses':max_streak,
          'advisory_only':True,'execution_enabled':False}
        if starting_equity is not None:
            equity=float(starting_equity); peak=equity; max_dd_pct=0.0; current_dd_pct=0.0; daily_pct={};
            for item in curve:
                equity+=item['trade_pnl']; peak=max(peak,equity)
                current_dd_pct=(peak-equity)/peak*100 if peak>0 else None
                if current_dd_pct is not None: max_dd_pct=max(max_dd_pct,current_dd_pct)
            result.update({'starting_equity_reference':float(starting_equity),'realized_equity_after_closed_trades':equity,
              'max_drawdown_pct_on_realized_equity':round(max_dd_pct,6),'current_drawdown_pct_on_realized_equity':round(current_dd_pct or 0,6),
              'drawdown_pct_scope':'closed-trade realized equity only; excludes open-position mark-to-market'})
        return result
    except (sqlite3.Error,OSError,ValueError,TypeError) as exc:
        return {'status':'UNAVAILABLE','reason':f'Read-only snapshot error: {type(exc).__name__}','advisory_only':True}
