"""SQLite-backed signal journal and conservative OHLC outcome evaluation."""
from __future__ import annotations
import sqlite3, json, time, math
from datetime import UTC, datetime
from pathlib import Path

from atlas.trading.prediction_time import evaluate_target_timing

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
                expected_time_min_seconds REAL,
                expected_time_max_seconds REAL,
                prediction_expiry_seconds REAL,
                target_hit_ts_ms INTEGER,
                target_elapsed_seconds REAL,
                temporal_status TEXT NOT NULL DEFAULT 'UNCONFIGURED',
                temporal_error_seconds REAL,
                temporal_abs_error_seconds REAL,
                UNIQUE(symbol,timeframe,side,signal_ts)
            )""")
            existing = {row[1] for row in c.execute("PRAGMA table_info(signals)")}
            migrations = {
                "expected_time_min_seconds": "REAL",
                "expected_time_max_seconds": "REAL",
                "prediction_expiry_seconds": "REAL",
                "target_hit_ts_ms": "INTEGER",
                "target_elapsed_seconds": "REAL",
                "temporal_status": "TEXT NOT NULL DEFAULT 'UNCONFIGURED'",
                "temporal_error_seconds": "REAL",
                "temporal_abs_error_seconds": "REAL",
            }
            for name, definition in migrations.items():
                if name not in existing:
                    c.execute(f"ALTER TABLE signals ADD COLUMN {name} {definition}")
            c.execute("CREATE INDEX IF NOT EXISTS idx_signals_open ON signals(status, symbol, timeframe)")
            c.execute("""CREATE TABLE IF NOT EXISTS signal_targets (
                id INTEGER PRIMARY KEY,
                signal_id INTEGER NOT NULL REFERENCES signals(id) ON DELETE CASCADE,
                target_key TEXT NOT NULL,
                target_price REAL NOT NULL CHECK(target_price > 0),
                expected_time_min_seconds REAL,
                expected_time_max_seconds REAL,
                prediction_expiry_seconds REAL,
                hit_ts_ms INTEGER,
                elapsed_seconds REAL,
                temporal_status TEXT NOT NULL DEFAULT 'UNCONFIGURED',
                temporal_error_seconds REAL,
                temporal_abs_error_seconds REAL,
                evaluated_at_ms INTEGER,
                UNIQUE(signal_id, target_key)
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_signal_targets_signal ON signal_targets(signal_id, target_key)")
            # Additive compatibility: legacy single-target signals become TP1 records.
            c.execute("""INSERT OR IGNORE INTO signal_targets(
                signal_id,target_key,target_price,expected_time_min_seconds,
                expected_time_max_seconds,prediction_expiry_seconds,hit_ts_ms,
                elapsed_seconds,temporal_status,temporal_error_seconds,temporal_abs_error_seconds)
                SELECT id,'TP1',target,expected_time_min_seconds,expected_time_max_seconds,
                prediction_expiry_seconds,target_hit_ts_ms,target_elapsed_seconds,
                temporal_status,temporal_error_seconds,temporal_abs_error_seconds
                FROM signals""")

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
        expected_min = signal.get("expected_time_min_seconds")
        expected_max = signal.get("expected_time_max_seconds")
        expiry = signal.get("prediction_expiry_seconds")
        if (expected_min is None) != (expected_max is None):
            raise ValueError("both expected_time_min_seconds and expected_time_max_seconds are required")
        for value, name in ((expected_min, "expected_time_min_seconds"), (expected_max, "expected_time_max_seconds"), (expiry, "prediction_expiry_seconds")):
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0):
                raise ValueError(f"{name} must be finite and non-negative")
        if expected_min is not None and float(expected_min) > float(expected_max):
            raise ValueError("expected_time_min_seconds cannot exceed expected_time_max_seconds")
        if expected_max is not None and (expiry is None or float(expiry) < float(expected_max)):
            raise ValueError("prediction_expiry_seconds must be present and >= expected_time_max_seconds")
        if side=="LONG" and not stop<entry<target: raise ValueError("invalid LONG bracket")
        if side=="SHORT" and not target<entry<stop: raise ValueError("invalid SHORT bracket")
        with self._connect() as c:
            existing=c.execute("SELECT id FROM signals WHERE symbol=? AND timeframe=? AND side=? AND signal_ts=?",(sym,tf,side,ts)).fetchone()
            if existing: return int(existing["id"])
            conflicting=c.execute("SELECT id FROM signals WHERE symbol=? AND timeframe=? AND signal_ts=? LIMIT 1",(sym,tf,ts)).fetchone()
            if conflicting: return None
            # Cooldown blocks repeated same-side alerts, but allows a new signal after expiry.
            recent=c.execute("SELECT id FROM signals WHERE symbol=? AND timeframe=? AND side=? AND created_ts>? ORDER BY created_ts DESC LIMIT 1",(sym,tf,side,int(time.time())-cooldown_seconds)).fetchone()
            if recent: return None
            cur=c.execute("""INSERT INTO signals(symbol,timeframe,side,signal_ts,entry,stop,target,score,reasons,provider,created_ts,
                expected_time_min_seconds,expected_time_max_seconds,prediction_expiry_seconds)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(sym,tf,side,ts,entry,stop,target,float(signal.get("confidence_score",0)),json.dumps(signal.get("reasons",[])),str(signal.get("provider","")),int(time.time()),expected_min,expected_max,expiry))
            signal_id = int(cur.lastrowid)
            target_specs = signal.get("targets") or [{
                "key": "TP1", "price": target,
                "expected_time_min_seconds": expected_min,
                "expected_time_max_seconds": expected_max,
                "prediction_expiry_seconds": expiry,
            }]
            seen_keys = set()
            for spec in target_specs:
                key = str(spec.get("key", "")).strip().upper()
                price = float(spec.get("price"))
                tmin = spec.get("expected_time_min_seconds")
                tmax = spec.get("expected_time_max_seconds")
                texpiry = spec.get("prediction_expiry_seconds")
                if not key or len(key) > 16 or key in seen_keys:
                    raise ValueError("target keys must be unique non-empty labels up to 16 characters")
                seen_keys.add(key)
                if not math.isfinite(price) or price <= 0:
                    raise ValueError("target prices must be finite and positive")
                if side == "LONG" and price <= entry or side == "SHORT" and price >= entry:
                    raise ValueError(f"{key} is on the wrong side of entry")
                if (tmin is None) != (tmax is None):
                    raise ValueError(f"{key}: both expected timing bounds are required")
                for value, name in ((tmin, "expected_time_min_seconds"), (tmax, "expected_time_max_seconds"), (texpiry, "prediction_expiry_seconds")):
                    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0):
                        raise ValueError(f"{key}: {name} must be finite and non-negative")
                if tmin is not None and float(tmin) > float(tmax):
                    raise ValueError(f"{key}: expected minimum cannot exceed expected maximum")
                if tmax is not None and (texpiry is None or float(texpiry) < float(tmax)):
                    raise ValueError(f"{key}: expiry must be >= expected maximum")
                c.execute("""INSERT INTO signal_targets(signal_id,target_key,target_price,
                    expected_time_min_seconds,expected_time_max_seconds,prediction_expiry_seconds)
                    VALUES(?,?,?,?,?,?)""", (signal_id,key,price,tmin,tmax,texpiry))
            return signal_id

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
            temporal_status = row["temporal_status"] or "UNCONFIGURED"
            target_hit_ts_ms = row["target_hit_ts_ms"]
            target_elapsed_seconds = row["target_elapsed_seconds"]
            temporal_error_seconds = row["temporal_error_seconds"]
            temporal_abs_error_seconds = row["temporal_abs_error_seconds"]
            observed_ts = int(future[-1]["timestamp_ms"]) if future else int(row["signal_ts"])
            if resolved == "WIN":
                target_hit_ts_ms = int(exitts)
                target_elapsed_seconds = (target_hit_ts_ms - int(row["signal_ts"])) / 1000.0
                if row["expected_time_min_seconds"] is not None:
                    issued = datetime.fromtimestamp(int(row["signal_ts"]) / 1000.0, tz=UTC)
                    hit = datetime.fromtimestamp(target_hit_ts_ms / 1000.0, tz=UTC)
                    timing = evaluate_target_timing(
                        issued_at=issued, observed_at=hit, hit_at=hit,
                        expected_min_seconds=float(row["expected_time_min_seconds"]),
                        expected_max_seconds=float(row["expected_time_max_seconds"]),
                        expiry_seconds=float(row["prediction_expiry_seconds"]),
                    )
                    temporal_status = timing.status
                    temporal_error_seconds = timing.signed_error_seconds
                    temporal_abs_error_seconds = timing.absolute_error_seconds
                elif row["prediction_expiry_seconds"] is not None:
                    issued = datetime.fromtimestamp(int(row["signal_ts"]) / 1000.0, tz=UTC)
                    hit = datetime.fromtimestamp(target_hit_ts_ms / 1000.0, tz=UTC)
                    expiry_at = issued.timestamp() + float(row["prediction_expiry_seconds"])
                    temporal_status = "AFTER_EXPIRY" if hit.timestamp() > expiry_at else "HIT_UNSCORED"
                else:
                    temporal_status = "HIT_UNSCORED"
            elif resolved == "LOSS":
                temporal_status = "STOP_BEFORE_TARGET"
            elif resolved == "AMBIGUOUS":
                temporal_status = "AMBIGUOUS"
            elif row["prediction_expiry_seconds"] is not None:
                issued = datetime.fromtimestamp(int(row["signal_ts"]) / 1000.0, tz=UTC)
                observed = datetime.fromtimestamp(observed_ts / 1000.0, tz=UTC)
                timing = evaluate_target_timing(
                    issued_at=issued, observed_at=observed, hit_at=None,
                    expected_min_seconds=float(row["expected_time_min_seconds"] or 0.0),
                    expected_max_seconds=float(row["expected_time_max_seconds"] or 0.0),
                    expiry_seconds=float(row["prediction_expiry_seconds"]),
                )
                temporal_status = timing.status
            c.execute("""UPDATE signals SET status=?,outcome=?,exit_price=?,exit_ts=?,result_r=?,mfe_r=?,mae_r=?,
                target_hit_ts_ms=?,target_elapsed_seconds=?,temporal_status=?,temporal_error_seconds=?,temporal_abs_error_seconds=? WHERE id=?""",
                ("RESOLVED" if resolved else "OPEN",resolved,exitp,exitts,rr,mfe,mae,target_hit_ts_ms,target_elapsed_seconds,temporal_status,temporal_error_seconds,temporal_abs_error_seconds,int(signal_id)))
            updated=c.execute("SELECT * FROM signals WHERE id=?",(int(signal_id),)).fetchone()
            return dict(updated)

    def evaluate_targets(self, signal_id, candles, *, include_signal_timestamp=False):
        """Evaluate each TP independently; same-candle stop/target remains ambiguous.

        Set include_signal_timestamp=True only when signal_ts is the close boundary
        and the first post-signal candle opens at that exact timestamp.
        """
        ordered = sorted(candles, key=lambda x: int(x["timestamp_ms"]))
        timestamps = [int(x["timestamp_ms"]) for x in ordered]
        if len(set(timestamps)) != len(timestamps):
            raise ValueError("Duplicate evaluation candle timestamps")
        for candle in ordered:
            high, low, close = (float(candle[k]) for k in ("high", "low", "close"))
            if not all(math.isfinite(v) for v in (high, low, close)) or low <= 0 or high < low:
                raise ValueError("Invalid evaluation candle OHLC")
        now_ms = int(time.time() * 1000)
        with self._connect() as c:
            signal = c.execute("SELECT * FROM signals WHERE id=?", (int(signal_id),)).fetchone()
            if signal is None:
                raise KeyError(signal_id)
            targets = c.execute(
                "SELECT * FROM signal_targets WHERE signal_id=? ORDER BY target_key",
                (int(signal_id),),
            ).fetchall()
            comparator = (lambda stamp: stamp >= int(signal["signal_ts"])) if include_signal_timestamp else (lambda stamp: stamp > int(signal["signal_ts"]))
            future = [x for x in ordered if comparator(int(x["timestamp_ms"]))]
            results = []
            for target in targets:
                status = "UNCONFIGURED"
                hit_ts = elapsed = error = abs_error = None
                observed_ms = int(future[-1]["timestamp_ms"]) if future else int(signal["signal_ts"])
                for candle in future:
                    high, low = float(candle["high"]), float(candle["low"])
                    stop_hit = high >= float(signal["stop"]) if signal["side"] == "SHORT" else low <= float(signal["stop"])
                    target_hit = low <= float(target["target_price"]) if signal["side"] == "SHORT" else high >= float(target["target_price"])
                    if stop_hit and target_hit:
                        status = "AMBIGUOUS"
                        observed_ms = int(candle["timestamp_ms"])
                        break
                    if stop_hit:
                        status = "STOP_BEFORE_TARGET"
                        observed_ms = int(candle["timestamp_ms"])
                        break
                    if target_hit:
                        hit_ts = int(candle["timestamp_ms"])
                        elapsed = (hit_ts - int(signal["signal_ts"])) / 1000.0
                        observed_ms = hit_ts
                        if target["expected_time_min_seconds"] is not None:
                            issued = datetime.fromtimestamp(int(signal["signal_ts"]) / 1000.0, tz=UTC)
                            hit = datetime.fromtimestamp(hit_ts / 1000.0, tz=UTC)
                            timing = evaluate_target_timing(
                                issued_at=issued, observed_at=hit, hit_at=hit,
                                expected_min_seconds=float(target["expected_time_min_seconds"]),
                                expected_max_seconds=float(target["expected_time_max_seconds"]),
                                expiry_seconds=float(target["prediction_expiry_seconds"]),
                            )
                            status = timing.status
                            error = timing.signed_error_seconds
                            abs_error = timing.absolute_error_seconds
                        elif target["prediction_expiry_seconds"] is not None:
                            expiry_ms = int(signal["signal_ts"]) + float(target["prediction_expiry_seconds"]) * 1000
                            status = "AFTER_EXPIRY" if hit_ts > expiry_ms else "HIT_UNSCORED"
                        else:
                            status = "HIT_UNSCORED"
                        break
                else:
                    if target["prediction_expiry_seconds"] is not None:
                        issued = datetime.fromtimestamp(int(signal["signal_ts"]) / 1000.0, tz=UTC)
                        observed = datetime.fromtimestamp(observed_ms / 1000.0, tz=UTC)
                        timing = evaluate_target_timing(
                            issued_at=issued, observed_at=observed, hit_at=None,
                            expected_min_seconds=float(target["expected_time_min_seconds"] or 0.0),
                            expected_max_seconds=float(target["expected_time_max_seconds"] or 0.0),
                            expiry_seconds=float(target["prediction_expiry_seconds"]),
                        )
                        status = timing.status
                c.execute("""UPDATE signal_targets SET hit_ts_ms=?,elapsed_seconds=?,
                    temporal_status=?,temporal_error_seconds=?,temporal_abs_error_seconds=?,
                    evaluated_at_ms=? WHERE id=?""",
                    (hit_ts, elapsed, status, error, abs_error, now_ms, int(target["id"])))
                row = c.execute("SELECT * FROM signal_targets WHERE id=?", (int(target["id"]),)).fetchone()
                results.append(dict(row))
            return results

    def target_history(self, signal_id):
        with self._connect() as c:
            return [dict(row) for row in c.execute(
                "SELECT * FROM signal_targets WHERE signal_id=? ORDER BY target_key",
                (int(signal_id),),
            )]

    def recent_targets(self, limit=100):
        with self._connect() as c:
            rows = c.execute("""SELECT t.*,s.symbol,s.timeframe,s.side,s.signal_ts
                FROM signal_targets t JOIN signals s ON s.id=t.signal_id
                ORDER BY s.signal_ts DESC,t.target_key LIMIT ?""",
                (max(1, min(500, int(limit))),)).fetchall()
        return [dict(row) for row in rows]

    def target_timing_stats(self):
        with self._connect() as c:
            rows = c.execute(
                "SELECT temporal_status,temporal_abs_error_seconds FROM signal_targets"
            ).fetchall()
        counts = {}
        for row in rows:
            key = str(row["temporal_status"] or "UNCONFIGURED")
            counts[key] = counts.get(key, 0) + 1
        errors = [float(row["temporal_abs_error_seconds"]) for row in rows if row["temporal_abs_error_seconds"] is not None]
        return {
            "target_count": len(rows),
            "status_counts": counts,
            "mean_absolute_time_error_seconds": round(sum(errors) / len(errors), 3) if errors else None,
        }

    def history(self, limit=100):
        with self._connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM signals ORDER BY created_ts DESC LIMIT ?",(max(1,min(500,int(limit))),))]

    def timing_stats(self):
        """Return separate prediction-timing metrics; never mix them with trade win rate."""
        with self._connect() as c:
            rows = c.execute(
                "SELECT temporal_status, temporal_abs_error_seconds FROM signals"
            ).fetchall()
        counts = {}
        for row in rows:
            status = str(row["temporal_status"] or "UNCONFIGURED")
            counts[status] = counts.get(status, 0) + 1
        scored = [
            float(row["temporal_abs_error_seconds"])
            for row in rows
            if row["temporal_abs_error_seconds"] is not None
        ]
        hits = sum(counts.get(status, 0) for status in ("EARLY", "ON_TIME", "LATE"))
        return {
            "prediction_count": len(rows),
            "timed_target_hits": hits,
            "early": counts.get("EARLY", 0),
            "on_time": counts.get("ON_TIME", 0),
            "late": counts.get("LATE", 0),
            "after_expiry": counts.get("AFTER_EXPIRY", 0),
            "stop_before_target": counts.get("STOP_BEFORE_TARGET", 0),
            "ambiguous": counts.get("AMBIGUOUS", 0),
            "pending": counts.get("PENDING", 0),
            "expired": counts.get("EXPIRED", 0),
            "unscored_hits": counts.get("HIT_UNSCORED", 0),
            "unconfigured": counts.get("UNCONFIGURED", 0),
            "mean_absolute_time_error_seconds": round(sum(scored) / len(scored), 3) if scored else None,
            "status_counts": counts,
        }

    def stats(self):
        with self._connect() as c:
            rows=c.execute("SELECT outcome,result_r FROM signals WHERE status='RESOLVED' AND outcome IN ('WIN','LOSS','EXPIRED')").fetchall()
        rs=[float(r["result_r"]) for r in rows if r["result_r"] is not None]
        wins=sum(1 for r in rows if r["outcome"]=="WIN"); losses=sum(1 for r in rows if r["outcome"]=="LOSS")
        gross_win=sum(x for x in rs if x>0); gross_loss=abs(sum(x for x in rs if x<0))
        return {"resolved_count":len(rows),"wins":wins,"losses":losses,"win_rate_pct":round(wins/(wins+losses)*100,2) if wins+losses else None,
                "expectancy_r":round(sum(rs)/len(rs),4) if rs else None,"profit_factor":round(gross_win/gross_loss,4) if gross_loss else None,
                "note":"Outcomes are gross R, before fees, slippage, funding and execution effects."}
