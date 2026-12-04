"""SQLite-backed signal journal and conservative OHLC outcome evaluation."""
from __future__ import annotations
import sqlite3, json, time, math
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "runtime" / "state" / "signals.sqlite3"

class SignalStore:
    def __init__(self, path=DEFAULT_DB):
        self.path=Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self):
        c=sqlite3.connect(self.path, timeout=5)
        c.row_factory=sqlite3.Row
        return c

    def _init(self):
        with self._connect() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
                side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
                signal_ts INTEGER NOT NULL, entry REAL NOT NULL, stop REAL NOT NULL,
                target REAL NOT NULL, score REAL NOT NULL, reasons TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'OPEN',
                outcome TEXT, exit_price REAL, exit_ts INTEGER, result_r REAL,
                mfe_r REAL, mae_r REAL, created_ts INTEGER NOT NULL,
                UNIQUE(symbol,timeframe,side,signal_ts)
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_signals_open ON signals(status, symbol, timeframe)")

    def record(self, signal, *, cooldown_seconds=900):
        side=signal.get("direction")
        if side not in ("LONG","SHORT"): return None
        sym=str(signal.get("symbol","")).upper(); tf=str(signal.get("timeframe",""))
        entry=float(signal["entry_reference"]); stop=float(signal["stop_loss"]); target=float(signal["take_profit"])
        raw_ts=signal.get("exchange_candle_timestamp_ms") or signal.get("signal_ts") or time.time()*1000
        if isinstance(raw_ts,bool) or not isinstance(raw_ts,(int,float)) or not math.isfinite(raw_ts):
            raise ValueError("signal timestamp must be finite numeric milliseconds")
        ts=int(raw_ts)
        cooldown_seconds=int(cooldown_seconds)
        if cooldown_seconds<0: raise ValueError("cooldown_seconds must be non-negative")
        if not sym or not tf or len(sym)>40 or len(tf)>12: raise ValueError("invalid symbol/timeframe")
        if not all(math.isfinite(x) and x>0 for x in (entry,stop,target)): raise ValueError("prices must be finite and positive")
        if not math.isfinite(float(signal.get("confidence_score",0))): raise ValueError("signal score must be finite")
        if side=="LONG" and not stop<entry<target: raise ValueError("invalid LONG bracket")
        if side=="SHORT" and not target<entry<stop: raise ValueError("invalid SHORT bracket")
        with self._connect() as c:
            existing=c.execute("SELECT id FROM signals WHERE symbol=? AND timeframe=? AND side=? AND signal_ts=?",(sym,tf,side,ts)).fetchone()
            if existing: return int(existing["id"])
            # Cooldown blocks repeated same-side alerts, but allows a new signal after expiry.
            recent=c.execute("SELECT id FROM signals WHERE symbol=? AND timeframe=? AND side=? AND created_ts>? ORDER BY created_ts DESC LIMIT 1",(sym,tf,side,int(time.time())-cooldown_seconds)).fetchone()
            if recent: return None
            cur=c.execute("""INSERT INTO signals(symbol,timeframe,side,signal_ts,entry,stop,target,score,reasons,provider,created_ts)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(sym,tf,side,ts,entry,stop,target,float(signal.get("confidence_score",0)),json.dumps(signal.get("reasons",[])),str(signal.get("provider","")),int(time.time())))
            return int(cur.lastrowid)

    def evaluate(self, signal_id, candles, *, horizon=48):
        """Candle rows require timestamp_ms/high/low. Ambiguous same-candle SL+TP is not guessed."""
        with self._connect() as c:
            row=c.execute("SELECT * FROM signals WHERE id=?",(int(signal_id),)).fetchone()
            if not row: raise KeyError(signal_id)
            if row["status"]!="OPEN": return dict(row)
            side=row["side"]; entry=row["entry"]; stop=row["stop"]; target=row["target"]
            if isinstance(horizon,bool) or not isinstance(horizon,int) or horizon<1 or horizon>10000:
                raise ValueError("horizon must be an integer in 1..10000")
            risk=abs(entry-stop); mfe=0.0; mae=0.0; resolved=None; exitp=None; exitts=None
            ordered=sorted(candles,key=lambda x:int(x["timestamp_ms"]))
            if len({int(x["timestamp_ms"]) for x in ordered})!=len(ordered):
                raise ValueError("Duplicate evaluation candle timestamps")
            if any(not all(math.isfinite(float(x[k])) for k in ("high","low","close")) or float(x["low"])<=0 or float(x["high"])<float(x["low"]) for x in ordered):
                raise ValueError("Invalid evaluation candle OHLC")
            future=[x for x in ordered if int(x["timestamp_ms"])>row["signal_ts"]][:max(1,int(horizon))]
            for candle in future:
                hi=float(candle["high"]); lo=float(candle["low"]); ts=int(candle["timestamp_ms"])
                if side=="LONG":
                    mfe=max(mfe,(hi-entry)/risk); mae=min(mae,(lo-entry)/risk)
                    sl=lo<=stop; tp=hi>=target
                else:
                    mfe=max(mfe,(entry-lo)/risk); mae=min(mae,(entry-hi)/risk)
                    sl=hi>=stop; tp=lo<=target
                if sl and tp: resolved="AMBIGUOUS"; exitp=None; exitts=ts; break
                if sl: resolved="LOSS"; exitp=stop; exitts=ts; break
                if tp: resolved="WIN"; exitp=target; exitts=ts; break
            if resolved is None and len(future)>=max(1,int(horizon)):
                resolved="EXPIRED"; exitp=float(future[-1]["close"]); exitts=int(future[-1]["timestamp_ms"])
            rr=None if exitp is None else ((exitp-entry)/risk if side=="LONG" else (entry-exitp)/risk)
            c.execute("UPDATE signals SET status=?,outcome=?,exit_price=?,exit_ts=?,result_r=?,mfe_r=?,mae_r=? WHERE id=?",
                ("RESOLVED" if resolved else "OPEN",resolved,exitp,exitts,rr,mfe,mae,int(signal_id)))
            updated=c.execute("SELECT * FROM signals WHERE id=?",(int(signal_id),)).fetchone()
            return dict(updated)

    def history(self, limit=100):
        with self._connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM signals ORDER BY created_ts DESC LIMIT ?",(max(1,min(500,int(limit))),))]

    def stats(self):
        """Return gross-R diagnostics; these are not net-of-cost trading results."""
        with self._connect() as c:
            rows=c.execute("SELECT outcome,result_r,mfe_r,mae_r FROM signals WHERE status='RESOLVED' AND outcome IN ('WIN','LOSS','EXPIRED','AMBIGUOUS') ORDER BY exit_ts,id").fetchall()
        metric_rows=[r for r in rows if r["outcome"] in ("WIN","LOSS","EXPIRED")]
        rs=[float(r["result_r"]) for r in metric_rows if r["result_r"] is not None]
        wins=sum(1 for r in metric_rows if r["outcome"]=="WIN")
        losses=sum(1 for r in metric_rows if r["outcome"]=="LOSS")
        gross_win=sum(x for x in rs if x>0); gross_loss=abs(sum(x for x in rs if x<0))
        # Sequential trade R equity for drawdown diagnostics; excludes unresolved/ambiguous.
        equity=peak=0.0; max_dd=0.0
        for value in rs:
            equity += value
            peak=max(peak,equity)
            max_dd=max(max_dd,peak-equity)
        avg_mfe=[float(r["mfe_r"]) for r in metric_rows if r["mfe_r"] is not None]
        avg_mae=[float(r["mae_r"]) for r in metric_rows if r["mae_r"] is not None]
        mean=sum(rs)/len(rs) if rs else None
        variance=(sum((x-mean)**2 for x in rs)/(len(rs)-1)) if len(rs)>1 and mean is not None else None
        return {"resolved_count":len(metric_rows),"wins":wins,"losses":losses,
                "win_rate_pct":round(wins/(wins+losses)*100,2) if wins+losses else None,
                "expectancy_r":round(mean,4) if mean is not None else None,
                "profit_factor":round(gross_win/gross_loss,4) if gross_loss else None,
                "total_r":round(sum(rs),4) if rs else None,
                "max_drawdown_r":round(max_dd,4) if rs else None,
                "sharpe_per_trade":round(mean/math.sqrt(variance),4) if mean is not None and variance is not None and variance>0 else None,
                "average_mfe_r":round(sum(avg_mfe)/len(avg_mfe),4) if avg_mfe else None,
                "average_mae_r":round(sum(avg_mae)/len(avg_mae),4) if avg_mae else None,
                "ambiguous_count":sum(1 for r in rows if r["outcome"]=="AMBIGUOUS"),
                "note":"Gross R diagnostics only; fees, slippage, funding, latency and fill quality are not modeled. Ambiguous same-candle SL/TP is excluded."}
