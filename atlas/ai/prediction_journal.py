"""Persistent, advisory-only AI prediction journal and deterministic horizon evaluator."""
from __future__ import annotations
import hashlib, json, math, sqlite3, time
from pathlib import Path
from typing import Any


DEFAULT_DB = Path(__file__).resolve().parents[2] / "runtime" / "state" / "ai_predictions.sqlite3"
VALID_SIDES = {"LONG", "SHORT", "HOLD"}

class PredictionJournal:
    def __init__(self, path: str | Path | None = None):
        # Resolve DEFAULT_DB at construction time so isolated runtimes/tests can
        # safely override it without mutating a function-definition default.
        self.path = Path(path) if path is not None else Path(DEFAULT_DB)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=8)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=8000")
        return conn

    def _init(self):
        with self._connect() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS ai_predictions (
                id TEXT PRIMARY KEY,
                created_ts INTEGER NOT NULL,
                created_ts_ms INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                horizon_bars INTEGER NOT NULL,
                agent TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                side TEXT NOT NULL CHECK(side IN ('LONG','SHORT','HOLD')),
                confidence REAL NOT NULL CHECK(confidence>=0 AND confidence<=1),
                entry_close REAL NOT NULL CHECK(entry_close>0),
                context_hash TEXT NOT NULL,
                summary TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                limitations_json TEXT NOT NULL,
                regime TEXT NOT NULL DEFAULT 'UNKNOWN',
                source_candle_ts_ms INTEGER,
                resolved_ts INTEGER,
                future_close REAL,
                forward_return REAL,
                directional_score REAL,
                status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','RESOLVED','INVALID')),
                UNIQUE(symbol,timeframe,horizon_bars,agent,model,created_ts,context_hash)
            )""")
            columns={row[1] for row in c.execute('PRAGMA table_info(ai_predictions)')}
            if 'regime' not in columns:
                c.execute("ALTER TABLE ai_predictions ADD COLUMN regime TEXT NOT NULL DEFAULT 'UNKNOWN'")
            if 'source_candle_ts_ms' not in columns:
                c.execute("ALTER TABLE ai_predictions ADD COLUMN source_candle_ts_ms INTEGER")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_prediction_source_candle ON ai_predictions(symbol,timeframe,horizon_bars,agent,provider,model,source_candle_ts_ms) WHERE source_candle_ts_ms IS NOT NULL")
            c.execute("CREATE INDEX IF NOT EXISTS idx_ai_predictions_pending ON ai_predictions(status,symbol,timeframe,created_ts)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_ai_predictions_resolved_agent_regime ON ai_predictions(status,agent,regime,horizon_bars)")

    @staticmethod
    def _safe_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def record(self, *, symbol: str, timeframe: str, horizon_bars: int, agent: str,
               provider: str, model: str, side: str, confidence: float, entry_close: float,
               context: dict, summary: str = "", evidence: list[str] | tuple = (),
               limitations: list[str] | tuple = (), regime: str = 'UNKNOWN', created_ts: int | None = None, created_ts_ms: int | None = None, source_candle_ts_ms: int | None = None) -> str:
        sym = str(symbol).strip().upper(); tf = str(timeframe).strip(); ag = str(agent).strip()
        if not sym or len(sym)>40 or not tf or len(tf)>12 or not ag or len(ag)>64:
            raise ValueError("invalid symbol/timeframe/agent")
        if side not in VALID_SIDES: raise ValueError("side must be LONG, SHORT or HOLD")
        regime=str(regime).strip().upper()
        if regime not in {'TREND','RANGE','HIGH_VOLATILITY','UNKNOWN'}: raise ValueError('invalid regime')
        if isinstance(confidence,bool) or not isinstance(confidence,(int,float)) or not math.isfinite(confidence) or not 0<=confidence<=1:
            raise ValueError("confidence must be finite in [0,1]")
        if side=="HOLD" and confidence!=0: raise ValueError("HOLD requires zero directional confidence")
        if isinstance(horizon_bars,bool) or not isinstance(horizon_bars,int) or not 1<=horizon_bars<=10000:
            raise ValueError("horizon_bars must be 1..10000")
        if isinstance(entry_close,bool) or not isinstance(entry_close,(int,float)) or not math.isfinite(entry_close) or entry_close<=0:
            raise ValueError("entry_close must be finite and positive")
        if not isinstance(context,dict): raise ValueError("context must be a JSON object")
        if not isinstance(summary,str) or len(summary)>1000: raise ValueError("summary length invalid")
        for items in (evidence,limitations):
            if not isinstance(items,(list,tuple)) or len(items)>12 or any(not isinstance(x,str) or len(x)>300 for x in items):
                raise ValueError("evidence/limitations must be bounded string lists")
        stamp=int(time.time()) if created_ts is None else int(created_ts)
        stamp_ms=(stamp*1000 if created_ts_ms is None else int(created_ts_ms))
        if stamp_ms < 0 or abs(stamp_ms-stamp*1000)>1000: raise ValueError("created_ts_ms must align with created_ts seconds")
        if source_candle_ts_ms is not None and (isinstance(source_candle_ts_ms, bool) or not isinstance(source_candle_ts_ms, int) or source_candle_ts_ms <= 0):
            raise ValueError("source_candle_ts_ms must be a positive integer when supplied")
        ctx_hash=hashlib.sha256(self._safe_json(context).encode()).hexdigest()
        raw=f"{sym}|{tf}|{horizon_bars}|{ag}|{model}|{stamp_ms}|{ctx_hash}|{regime}|{source_candle_ts_ms}"
        pid=hashlib.sha256(raw.encode()).hexdigest()
        with self._connect() as c:
            c.execute("""INSERT OR IGNORE INTO ai_predictions
                (id,created_ts,created_ts_ms,symbol,timeframe,horizon_bars,agent,provider,model,side,confidence,entry_close,context_hash,summary,evidence_json,limitations_json,regime,source_candle_ts_ms)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(pid,stamp,stamp_ms,sym,tf,horizon_bars,ag,str(provider)[:80],str(model)[:120],side,float(confidence),float(entry_close),ctx_hash,summary,self._safe_json(list(evidence)),self._safe_json(list(limitations)),regime,source_candle_ts_ms))
            if source_candle_ts_ms is not None:
                stored = c.execute("SELECT id FROM ai_predictions WHERE symbol=? AND timeframe=? AND horizon_bars=? AND agent=? AND provider=? AND model=? AND source_candle_ts_ms=?",
                                    (sym,tf,horizon_bars,ag,str(provider)[:80],str(model)[:120],source_candle_ts_ms)).fetchone()
                if stored is not None:
                    return str(stored["id"])
        return pid


    def resolve(self, prediction_id: str, *, candles: list[dict], now_ts: int | None = None, now_ms: int | None = None, neutral_band_bps: float = 0.0) -> dict:
        """Resolve on completed candles using exchange OHLCV open-time timestamps.

        The selected candle must close strictly after the prediction timestamp and
        be fully closed by now_ms. Unknown timeframes fail closed.
        """
        intervals={'1m':60000,'3m':180000,'5m':300000,'15m':900000,'30m':1800000,
                 '1h':3600000,'2h':7200000,'4h':14400000,'6h':21600000,'12h':43200000,'1d':86400000}
        with self._connect() as c:
            row=c.execute("SELECT * FROM ai_predictions WHERE id=?",(prediction_id,)).fetchone()
            if row is None: raise KeyError(prediction_id)
            if row['status']!='PENDING': return dict(row)
            if not isinstance(candles,list): raise ValueError("candles must be a list")
            interval=intervals.get(row['timeframe'])
            if interval is None: raise ValueError("unsupported timeframe; cannot safely resolve candle close times")
            current_ms=int(now_ms) if now_ms is not None else int(time.time()*1000)
            ordered=sorted(candles,key=lambda x:int(x['timestamp_ms']))
            timestamps=[int(x['timestamp_ms']) for x in ordered]
            if len(timestamps)!=len(set(timestamps)): raise ValueError("duplicate candle timestamps")
            if any(ts<0 for ts in timestamps): raise ValueError("invalid candle timestamp")
            prediction_ms=int(row['created_ts_ms'])
            # OHLCV timestamps are candle-open times. Start at the first candle
            # whose OPEN is at/after the next timeframe boundary. A candle that
            # was already in progress when the prediction was issued is excluded:
            # its close contains pre-prediction price movement and would leak data.
            first_future_open=((prediction_ms + interval - 1)//interval)*interval
            post_prediction=[x for x in ordered if int(x['timestamp_ms'])>=first_future_open]
            if not post_prediction:
                # The router deliberately drops the still-forming candle.
                # Therefore absence remains normal until the first eligible
                # candle has CLOSED, not merely until its open time has passed.
                # Only after that close deadline can absence indicate a gap.
                if first_future_open + interval > current_ms:
                    return dict(row)
                raise ValueError("gap before first fully post-prediction candle")
            if int(post_prediction[0]['timestamp_ms']) != first_future_open:
                raise ValueError("gap before first fully post-prediction candle")
            future=[x for x in post_prediction if int(x['timestamp_ms'])+interval<=current_ms]
            if len(future)<row['horizon_bars']: return dict(row)
            selected=future[:row['horizon_bars']]
            selected_ts=[int(x['timestamp_ms']) for x in selected]
            if any(b-a!=interval for a,b in zip(selected_ts,selected_ts[1:])):
                raise ValueError("gap in future candle horizon")
            target=selected[-1]
            close=float(target['close'])
            if not math.isfinite(close) or close<=0: raise ValueError("invalid future close")
            if isinstance(neutral_band_bps,bool) or not isinstance(neutral_band_bps,(int,float)) or not math.isfinite(neutral_band_bps) or not 0<=neutral_band_bps<=10000: raise ValueError("neutral_band_bps must be in 0..10000")
            ret=(close-float(row['entry_close']))/float(row['entry_close'])
            neutral=float(neutral_band_bps)/10000.0
            score=None if row['side']=='HOLD' or abs(ret)<=neutral else (1.0 if (ret>0 if row['side']=='LONG' else ret<0) else 0.0)
            resolved=int(now_ts) if now_ts is not None else int(time.time())
            c.execute("UPDATE ai_predictions SET status='RESOLVED',resolved_ts=?,future_close=?,forward_return=?,directional_score=? WHERE id=? AND status='PENDING'",(resolved,close,ret,score,prediction_id))
            return dict(c.execute("SELECT * FROM ai_predictions WHERE id=?",(prediction_id,)).fetchone())

    def pending(self, *, limit: int = 500, symbol: str | None = None,
                timeframe: str | None = None) -> list[dict]:
        """Return bounded pending observations for an external read-only evaluator."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit must be an integer in 1..5000")
        where = ["status='PENDING'"]
        args: list[Any] = []
        if symbol is not None:
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError("symbol must be non-empty")
            where.append("symbol=?"); args.append(symbol.strip().upper())
        if timeframe is not None:
            if not isinstance(timeframe, str) or not timeframe.strip():
                raise ValueError("timeframe must be non-empty")
            where.append("timeframe=?"); args.append(timeframe.strip())
        args.append(limit)
        with self._connect() as c:
            rows = c.execute(
                "SELECT * FROM ai_predictions WHERE " + " AND ".join(where) +
                " ORDER BY created_ts_ms,id LIMIT ?", args
            ).fetchall()
        return [dict(row) for row in rows]

    def stats(self, *, symbol: str | None = None, timeframe: str | None = None, horizon_bars: int | None = None) -> dict:
        where=["status='RESOLVED'","side IN ('LONG','SHORT')","directional_score IS NOT NULL"]
        args=[]
        if symbol: where.append('symbol=?'); args.append(symbol.upper())
        if timeframe: where.append('timeframe=?'); args.append(timeframe)
        if horizon_bars is not None: where.append('horizon_bars=?'); args.append(int(horizon_bars))
        with self._connect() as c:
            rows=c.execute('SELECT confidence,directional_score,forward_return FROM ai_predictions WHERE '+' AND '.join(where),args).fetchall()
        n=len(rows)
        accuracy=sum(float(r['directional_score']) for r in rows)/n if n else None
        brier=sum((float(r['confidence'])-float(r['directional_score']))**2 for r in rows)/n if n else None
        bins=[]
        for low in (0.0,0.2,0.4,0.6,0.8):
            subset=[r for r in rows if low <= float(r['confidence']) < low+0.2 or (low==0.8 and float(r['confidence'])==1.0)]
            if subset:
                bins.append({'lower':low,'upper':min(1.0,low+0.2),'n':len(subset),
                             'mean_confidence':sum(float(r['confidence']) for r in subset)/len(subset),
                             'accuracy':sum(float(r['directional_score']) for r in subset)/len(subset)})
        return {'sample_size':n,'directional_accuracy':accuracy,'brier_score':brier,
                'mean_confidence':sum(float(r['confidence']) for r in rows)/n if n else None,
                'mean_forward_return':sum(float(r['forward_return']) for r in rows)/n if n else None,
                'calibration_bins':bins,
                'warning':'small sample; not a trading edge or profitability estimate' if n<100 else 'directional metric only; costs and strategy rules not modeled'}

    def adaptive_evidence(self, *, minimum_samples: int = 30, minimum_time_blocks: int = 30, symbol: str | None = None, timeframe: str | None = None, horizon_bars: int | None = None):
        """Return resolved forecast metrics grouped by agent/regime. Missing data stays missing."""
        if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 1:
            raise ValueError('minimum_samples must be positive integer')
        if isinstance(minimum_time_blocks, bool) or not isinstance(minimum_time_blocks, int) or minimum_time_blocks < 1:
            raise ValueError('minimum_time_blocks must be positive integer')
        where=["status='RESOLVED'", "side IN ('LONG','SHORT')", "directional_score IS NOT NULL"]
        args=[]
        if symbol is not None:
            if not isinstance(symbol,str) or not symbol.strip(): raise ValueError('symbol must be non-empty')
            where.append('symbol=?'); args.append(symbol.strip().upper())
        if timeframe is not None:
            if not isinstance(timeframe,str) or not timeframe.strip(): raise ValueError('timeframe must be non-empty')
            where.append('timeframe=?'); args.append(timeframe.strip())
        if horizon_bars is not None:
            if isinstance(horizon_bars,bool) or not isinstance(horizon_bars,int) or not 1<=horizon_bars<=10000: raise ValueError('horizon_bars must be 1..10000')
            where.append('horizon_bars=?'); args.append(horizon_bars)
        with self._connect() as c:
            rows=[dict(r) for r in c.execute('SELECT agent,regime,confidence,directional_score,source_candle_ts_ms,created_ts_ms FROM ai_predictions WHERE '+' AND '.join(where),args)]
        if not rows:
            return {'status':'NO_HISTORY','sample_size':0,'minimum_samples':minimum_samples,'minimum_time_blocks':minimum_time_blocks,'weights':[], 'message':'No resolved directional observations yet.'}
        grouped={}
        for r in rows: grouped.setdefault((r['agent'],r['regime']),[]).append(r)
        from atlas.ai.adaptive_intelligence import AgentEvidence, build_regime_weights
        evidence=[]
        for (agent,regime),items in sorted(grouped.items()):
            n=len(items); acc=sum(float(x['directional_score']) for x in items)/n
            time_blocks=len({int(x.get('source_candle_ts_ms') or x.get('created_ts_ms') or 0)//86_400_000 for x in items})
            brier=sum((float(x['confidence'])-float(x['directional_score']))**2 for x in items)/n
            evidence.append(AgentEvidence(agent,regime,n,acc,brier,sum(float(x['confidence']) for x in items)/n,f'UNASSESSED:{agent}',time_blocks))
        weights=build_regime_weights(evidence,minimum_samples=minimum_samples,minimum_time_blocks=minimum_time_blocks)
        status='READY' if any(w.status=='ELIGIBLE' for w in weights) else 'INSUFFICIENT_SAMPLE'
        return {'status':status,'sample_size':len(rows),'minimum_samples':minimum_samples,'minimum_time_blocks':minimum_time_blocks,'weights':weights,
                'independence':'NOT_MEASURED; independence groups are placeholders',
                'scope':'forecast diagnostics only; advisory, no execution authorization'}

    def agent_scorecard(self, *, minimum_samples: int = 100, minimum_time_blocks: int = 30,
                       symbol: str | None = None, timeframe: str | None = None,
                       horizon_bars: int | None = None) -> dict:
        """Return per-agent diagnostics grouped by forecast horizon; never pool horizons.

        Scores only resolved LONG/SHORT observations. HOLD and neutral-band results
        are excluded. This report has no strategy PnL or execution authority.
        """
        if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 1:
            raise ValueError("minimum_samples must be positive integer")
        if (isinstance(minimum_time_blocks, bool) or
                not isinstance(minimum_time_blocks, int) or minimum_time_blocks < 1):
            raise ValueError("minimum_time_blocks must be positive integer")
        where=["status='RESOLVED'", "side IN ('LONG','SHORT')", "directional_score IS NOT NULL"]
        args=[]
        if symbol is not None:
            if not isinstance(symbol, str) or not symbol.strip(): raise ValueError("symbol must be non-empty")
            where.append("symbol=?"); args.append(symbol.strip().upper())
        if timeframe is not None:
            if not isinstance(timeframe, str) or not timeframe.strip(): raise ValueError("timeframe must be non-empty")
            where.append("timeframe=?"); args.append(timeframe.strip())
        if horizon_bars is not None:
            if isinstance(horizon_bars,bool) or not isinstance(horizon_bars,int) or not 1<=horizon_bars<=10000:
                raise ValueError("horizon_bars must be 1..10000")
            where.append("horizon_bars=?"); args.append(horizon_bars)
        with self._connect() as c:
            rows=[dict(row) for row in c.execute(
                "SELECT agent,symbol,timeframe,horizon_bars,regime,confidence,directional_score,forward_return,"
                "source_candle_ts_ms,created_ts_ms "
                "FROM ai_predictions WHERE " + " AND ".join(where) +
                " ORDER BY horizon_bars,agent,created_ts", args).fetchall()]
        buckets: dict[int, list[dict]] = {}
        for row in rows:
            buckets.setdefault(int(row["horizon_bars"]), []).append(row)
        from atlas.ai.scorecard import build_scorecard
        reports=[]
        for horizon, observations in sorted(buckets.items()):
            for observation in observations:
                # All assets and forecasts within one UTC day share a block.
                # This reduces same-day cross-asset and intraday serial
                # dependence; it does not prove independence between days.
                stamp_ms = int(observation.get("source_candle_ts_ms") or
                               observation.get("created_ts_ms") or 0)
                observation["independence_cluster"] = str(stamp_ms // 86_400_000)
            score=build_scorecard(observations, minimum_samples=minimum_samples,
                                  minimum_time_blocks=minimum_time_blocks)

            # Diagnostic slices expose asset/regime heterogeneity without ranking
            # tiny samples. These are descriptive only and never feed agent weights.
            def slice_metrics(dimension: str) -> list[dict]:
                grouped: dict[tuple[str, str], list[dict]] = {}
                for item in observations:
                    key = (str(item.get(dimension) or "UNKNOWN"), str(item["agent"]))
                    grouped.setdefault(key, []).append(item)
                output = []
                for (value, agent), items in sorted(grouped.items()):
                    n = len(items)
                    wins = sum(float(x["directional_score"]) for x in items)
                    brier = sum((float(x["confidence"]) - float(x["directional_score"])) ** 2 for x in items) / n
                    day_blocks = {int(x.get("source_candle_ts_ms") or x.get("created_ts_ms") or 0) // 86_400_000 for x in items}
                    output.append({
                        dimension: value, "agent": agent, "samples": n,
                        "time_blocks": len(day_blocks), "accuracy": round(wins / n, 4),
                        "brier": round(brier, 4),
                        "mean_confidence": round(sum(float(x["confidence"]) for x in items) / n, 4),
                        "status": "DESCRIPTIVE_ONLY_INSUFFICIENT_BLOCKS" if len(day_blocks) < minimum_time_blocks else "DESCRIPTIVE_ONLY",
                    })
                return output

            reports.append({"horizon_bars":horizon, "scorecard":score,
                "symbol_diagnostics":slice_metrics("symbol"),
                "regime_diagnostics":slice_metrics("regime")})
        return {"reports":reports, "resolved_directional_samples":len(rows),
                "minimum_samples":minimum_samples,
                "minimum_time_blocks":minimum_time_blocks,
                "scope":"per-agent forecasts grouped by horizon; advisory diagnostics only, not profitability or execution permission"}
