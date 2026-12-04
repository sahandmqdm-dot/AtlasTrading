"""Independent multi-bot paper ledger. No exchange execution or wallet access."""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from threading import RLock


def _valid_positive(value: object) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and isfinite(float(value)) and float(value) > 0)


class BotLedger:
    """SQLite paper ledger partitioned by bot_id; fee charged on entry and exit."""

    def __init__(self, database: str | Path = "runtime/bot_ledger.sqlite3", *,
                 fee_rate: float = 0.0005, slippage_rate: float = 0.0005):
        if not _valid_positive(fee_rate) and fee_rate != 0:
            raise ValueError("fee_rate must be finite and in [0, 0.1)")
        if not _valid_positive(slippage_rate) and slippage_rate != 0:
            raise ValueError("slippage_rate must be finite and in [0, 0.1)")
        if fee_rate >= 0.1 or slippage_rate >= 0.1:
            raise ValueError("fee/slippage rates must be below 0.1")
        self.fee_rate, self.slippage_rate = float(fee_rate), float(slippage_rate)
        self.lock = RLock()
        if str(database) != ":memory:":
            Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(database), timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS bot_positions(
          id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, symbol TEXT NOT NULL,
          timeframe TEXT NOT NULL, direction TEXT NOT NULL CHECK(direction IN ('LONG','SHORT')),
          quantity REAL NOT NULL, entry_price REAL NOT NULL, entry_fee REAL NOT NULL,
          opened_at TEXT NOT NULL, closed_at TEXT, exit_price REAL, exit_fee REAL,
          gross_pnl REAL, net_pnl REAL, signal_id TEXT, status TEXT NOT NULL CHECK(status IN ('OPEN','CLOSED')),
          stop_price REAL, take_profit REAL, mark_price REAL, mark_updated_at TEXT, funding_paid REAL NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS bot_one_open_symbol
          ON bot_positions(bot_id,symbol) WHERE status='OPEN';
        CREATE TABLE IF NOT EXISTS bot_trade_events(
          id INTEGER PRIMARY KEY, position_id INTEGER NOT NULL, bot_id TEXT NOT NULL,
          event TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bot_funding_events(
          funding_event_id TEXT PRIMARY KEY, symbol TEXT NOT NULL,
          funding_rate REAL NOT NULL, created_at TEXT NOT NULL);
        """)
        # Small forward-compatible migration for databases created by an earlier version.
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(bot_positions)")}
        migrations = {"signal_id": "TEXT", "stop_price": "REAL", "take_profit": "REAL", "mark_price": "REAL", "mark_updated_at": "TEXT", "funding_paid": "REAL NOT NULL DEFAULT 0"}
        for column, ddl in migrations.items():
            if column not in columns:
                self.db.execute(f"ALTER TABLE bot_positions ADD COLUMN {column} {ddl}")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS bot_signal_unique ON bot_positions(bot_id,signal_id) WHERE signal_id IS NOT NULL")
        self.db.commit()

    def open_position(self, *, bot_id: str, symbol: str, timeframe: str,
                      direction: str, entry_price: float, quantity: float,
                      signal_id: str | None = None, timestamp: datetime | None = None,
                      stop_price: float | None = None, take_profit: float | None = None) -> dict:
        with self.lock:
            if not isinstance(bot_id, str) or not bot_id.strip():
                raise ValueError("bot_id required")
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError("symbol required")
            if not isinstance(timeframe, str) or not timeframe.strip():
                raise ValueError("timeframe required")
            direction = direction.strip().upper() if isinstance(direction, str) else ""
            if direction not in ("LONG", "SHORT"):
                raise ValueError("direction must be LONG or SHORT")
            if not _valid_positive(entry_price) or not _valid_positive(quantity):
                raise ValueError("entry price and quantity must be finite positive")
            if timestamp is not None and (not isinstance(timestamp, datetime) or
                    timestamp.tzinfo is None or timestamp.utcoffset() is None):
                raise ValueError("timestamp must be timezone-aware")
            if signal_id is not None and (not isinstance(signal_id, str) or not signal_id.strip()):
                raise ValueError("signal_id must be a non-empty string when supplied")
            if stop_price is not None and not _valid_positive(stop_price):
                raise ValueError("stop_price must be finite positive")
            if take_profit is not None and not _valid_positive(take_profit):
                raise ValueError("take_profit must be finite positive")
            if stop_price is not None and ((direction == "LONG" and stop_price >= entry_price) or (direction == "SHORT" and stop_price <= entry_price)):
                raise ValueError("stop_price is on the wrong side of entry")
            if take_profit is not None and ((direction == "LONG" and take_profit <= entry_price) or (direction == "SHORT" and take_profit >= entry_price)):
                raise ValueError("take_profit is on the wrong side of entry")
            entry_price, quantity = float(entry_price), float(quantity)
            # Paper-only adverse slippage applied to entry; direction-aware.
            fill = entry_price * (1 + self.slippage_rate if direction == "LONG"
                                 else 1 - self.slippage_rate)
            fee = fill * quantity * self.fee_rate
            ts = (timestamp or datetime.now(UTC)).isoformat()
            self.db.execute("BEGIN IMMEDIATE")
            try:
                cur = self.db.execute("""INSERT INTO bot_positions
                  (bot_id,symbol,timeframe,direction,quantity,entry_price,entry_fee,opened_at,signal_id,status,stop_price,take_profit,mark_price,mark_updated_at)
                  VALUES(?,?,?,?,?,?,?,?,?, 'OPEN',?,?,?,?)""",
                  (bot_id.strip(), symbol.strip().upper(), timeframe.strip(), direction,
                   quantity, fill, fee, ts, signal_id.strip() if signal_id else None, stop_price, take_profit, fill, ts))
                pos_id = cur.lastrowid
                self.db.execute("INSERT INTO bot_trade_events(position_id,bot_id,event,payload,created_at) VALUES(?,?,?,?,?)",
                               (pos_id, bot_id.strip(), "OPEN", f"qty={quantity}; fill={fill}; fee={fee}", ts))
                row = dict(self.db.execute("SELECT * FROM bot_positions WHERE id=?", (pos_id,)).fetchone())
                self.db.commit()
                return row
            except Exception:
                self.db.rollback()
                raise

    def open_positions_batch(self, positions: list[dict], *, timestamp: datetime | None = None) -> list[dict]:
        """Atomically open a list of paper positions; any failure rolls back the entire batch."""
        if not isinstance(positions, list) or not positions:
            raise ValueError('positions must be a non-empty list')
        if timestamp is not None and (not isinstance(timestamp,datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None):
            raise ValueError('timestamp must be timezone-aware')
        ts=(timestamp or datetime.now(UTC)).isoformat()
        prepared=[]; keys=set()
        for item in positions:
            if not isinstance(item,dict): raise ValueError('each batch position must be a mapping')
            bot=item.get('bot_id'); symbol=item.get('symbol'); tf=item.get('timeframe'); direction=str(item.get('direction','')).upper()
            price=item.get('entry_price'); qty=item.get('quantity'); sig=item.get('signal_id'); stop=item.get('stop_price'); tp=item.get('take_profit')
            if not isinstance(bot,str) or not bot.strip() or not isinstance(symbol,str) or not symbol.strip() or not isinstance(tf,str) or not tf.strip(): raise ValueError('bot_id, symbol, timeframe required')
            if direction not in ('LONG','SHORT') or not _valid_positive(price) or not _valid_positive(qty): raise ValueError('invalid direction, entry price or quantity')
            if sig is not None and (not isinstance(sig,str) or not sig.strip()): raise ValueError('signal_id must be non-empty')
            if stop is not None and (not _valid_positive(stop) or (direction=='LONG' and stop>=price) or (direction=='SHORT' and stop<=price)): raise ValueError('invalid stop price')
            if tp is not None and (not _valid_positive(tp) or (direction=='LONG' and tp<=price) or (direction=='SHORT' and tp>=price)): raise ValueError('invalid take profit')
            key=(bot.strip(),symbol.strip().upper())
            if key in keys: raise ValueError('duplicate bot/symbol in batch')
            keys.add(key); prepared.append((bot.strip(),key[1],tf.strip(),direction,float(price),float(qty),sig.strip() if sig else None,stop,tp))
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                # Persist idempotency across process restarts. One central signal
                # may fan out to multiple bots in this batch, but that same signal
                # must never be replayed in a later batch after a restart/close.
                signal_ids = {row[6] for row in prepared if row[6] is not None}
                for signal_id in signal_ids:
                    duplicate = self.db.execute(
                        "SELECT 1 FROM bot_positions WHERE signal_id=? LIMIT 1",
                        (signal_id,),
                    ).fetchone()
                    if duplicate is not None:
                        raise sqlite3.IntegrityError("duplicate signal_id: already processed")
                results=[]
                for bot,symbol,tf,direction,price,qty,sig,stop,tp in prepared:
                    fill=price*(1+self.slippage_rate if direction=='LONG' else 1-self.slippage_rate); fee=fill*qty*self.fee_rate
                    cur=self.db.execute("INSERT INTO bot_positions(bot_id,symbol,timeframe,direction,quantity,entry_price,entry_fee,opened_at,signal_id,status,stop_price,take_profit,mark_price,mark_updated_at) VALUES(?,?,?,?,?,?,?,?,?,'OPEN',?,?,?,?)",(bot,symbol,tf,direction,qty,fill,fee,ts,sig,stop,tp,fill,ts))
                    posid=cur.lastrowid
                    self.db.execute('INSERT INTO bot_trade_events(position_id,bot_id,event,payload,created_at) VALUES(?,?,?,?,?)',(posid,bot,'OPEN',f'qty={qty}; fill={fill}; fee={fee}; batch=true',ts))
                    results.append(dict(self.db.execute('SELECT * FROM bot_positions WHERE id=?',(posid,)).fetchone()))
                self.db.commit(); return results
            except Exception:
                self.db.rollback(); raise


    def close_position(self, *, bot_id: str, symbol: str, exit_price: float,
                      timestamp: datetime | None = None) -> dict:
        with self.lock:
            if not isinstance(bot_id, str) or not bot_id.strip() or not isinstance(symbol, str) or not symbol.strip():
                raise ValueError("bot_id and symbol required")
            if not _valid_positive(exit_price):
                raise ValueError("exit price must be finite positive")
            if timestamp is not None and (not isinstance(timestamp, datetime) or
                    timestamp.tzinfo is None or timestamp.utcoffset() is None):
                raise ValueError("timestamp must be timezone-aware")
            ts = (timestamp or datetime.now(UTC)).isoformat()
            exit_price = float(exit_price)
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute("SELECT * FROM bot_positions WHERE bot_id=? AND symbol=? AND status='OPEN'",
                      (bot_id.strip(), symbol.strip().upper())).fetchone()
                if row is None:
                    raise ValueError("no open position for this bot/symbol")
                fill = exit_price * (1 - self.slippage_rate if row["direction"] == "LONG"
                                   else 1 + self.slippage_rate)
                exit_fee = fill * row["quantity"] * self.fee_rate
                gross = ((fill-row["entry_price"])*row["quantity"] if row["direction"] == "LONG"
                         else (row["entry_price"]-fill)*row["quantity"])
                net = gross - row["entry_fee"] - exit_fee - float(row["funding_paid"] or 0)
                cur = self.db.execute("""UPDATE bot_positions SET status='CLOSED',closed_at=?,
                  exit_price=?,exit_fee=?,gross_pnl=?,net_pnl=? WHERE id=? AND status='OPEN'""",
                  (ts, fill, exit_fee, gross, net, row["id"]))
                if cur.rowcount != 1:
                    raise RuntimeError("close state changed")
                self.db.execute("INSERT INTO bot_trade_events(position_id,bot_id,event,payload,created_at) VALUES(?,?,?,?,?)",
                    (row["id"], bot_id.strip(), "CLOSE", f"fill={fill}; gross={gross}; net={net}", ts))
                closed = dict(self.db.execute("SELECT * FROM bot_positions WHERE id=?", (row["id"],)).fetchone())
                self.db.commit()
                return closed
            except Exception:
                self.db.rollback()
                raise

    def update_mark(self, *, symbol: str, mark_price: float, timestamp: datetime | None = None) -> list[dict]:
        """Update paper mark price and close positions on stop/TP; stop wins if both crossed."""
        if not isinstance(symbol, str) or not symbol.strip() or not _valid_positive(mark_price):
            raise ValueError("symbol and positive mark_price required")
        if timestamp is not None and (not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None):
            raise ValueError("timestamp must be timezone-aware")
        ts = timestamp or datetime.now(UTC)
        symbol = symbol.strip().upper()
        with self.lock:
            rows = self.db.execute("SELECT * FROM bot_positions WHERE symbol=? AND status='OPEN'", (symbol,)).fetchall()
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("UPDATE bot_positions SET mark_price=?,mark_updated_at=? WHERE symbol=? AND status='OPEN'", (float(mark_price), ts.isoformat(), symbol))
                closed = []
                for row in rows:
                    direction = row['direction']
                    stop = row['stop_price']; tp = row['take_profit']
                    hit_stop = stop is not None and ((direction == 'LONG' and mark_price <= stop) or (direction == 'SHORT' and mark_price >= stop))
                    hit_tp = tp is not None and ((direction == 'LONG' and mark_price >= tp) or (direction == 'SHORT' and mark_price <= tp))
                    if hit_stop or hit_tp:
                        # If a mark crosses both levels, conservative stop-first policy.
                        target = float(stop if hit_stop else tp)
                        fill = target * (1-self.slippage_rate if direction == 'LONG' else 1+self.slippage_rate)
                        exit_fee = fill * row['quantity'] * self.fee_rate
                        gross = ((fill-row['entry_price'])*row['quantity'] if direction == 'LONG' else (row['entry_price']-fill)*row['quantity'])
                        net = gross - row['entry_fee'] - exit_fee - float(row['funding_paid'] or 0)
                        self.db.execute("UPDATE bot_positions SET status='CLOSED',closed_at=?,exit_price=?,exit_fee=?,gross_pnl=?,net_pnl=? WHERE id=? AND status='OPEN'", (ts.isoformat(),fill,exit_fee,gross,net,row['id']))
                        event = 'STOP_LOSS' if hit_stop else 'TAKE_PROFIT'
                        self.db.execute("INSERT INTO bot_trade_events(position_id,bot_id,event,payload,created_at) VALUES(?,?,?,?,?)",(row['id'],row['bot_id'],event,f'mark={mark_price}; exit_fill={fill}; net={net}',ts.isoformat()))
                        closed.append(dict(self.db.execute('SELECT * FROM bot_positions WHERE id=?',(row['id'],)).fetchone()))
                self.db.commit()
                return closed
            except Exception:
                self.db.rollback(); raise


    def apply_funding(self, *, symbol: str, funding_rate: float,
                      timestamp: datetime | None = None,
                      funding_event_id: str | None = None) -> int:
        """Apply funding once per exchange event when funding_event_id is supplied.

        Without an exchange event ID this retains legacy at-least-once behavior.
        Positive rates debit longs and credit shorts.
        """
        if (not isinstance(symbol, str) or not symbol.strip()
                or isinstance(funding_rate, bool)
                or not isinstance(funding_rate, (int, float))
                or not isfinite(float(funding_rate))):
            raise ValueError("symbol and finite funding_rate required")
        if timestamp is not None and (not isinstance(timestamp, datetime)
                or timestamp.tzinfo is None or timestamp.utcoffset() is None):
            raise ValueError("timestamp must be timezone-aware")
        if funding_event_id is not None and (not isinstance(funding_event_id, str)
                or not funding_event_id.strip()):
            raise ValueError("funding_event_id must be a non-empty string")
        event_time = (timestamp or datetime.now(UTC)).astimezone(UTC)
        ts = event_time.isoformat()
        symbol = symbol.strip().upper()
        rate = float(funding_rate)
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                if funding_event_id is not None:
                    event_id = funding_event_id.strip()
                    existing = self.db.execute(
                        "SELECT symbol, funding_rate FROM bot_funding_events WHERE funding_event_id=?",
                        (event_id,),
                    ).fetchone()
                    if existing is not None:
                        if existing["symbol"] != symbol or existing["funding_rate"] != rate:
                            raise ValueError("funding_event_id was reused with different event data")
                        self.db.commit()
                        return 0
                    self.db.execute(
                        "INSERT INTO bot_funding_events(funding_event_id,symbol,funding_rate,created_at) VALUES(?,?,?,?)",
                        (event_id, symbol, rate, ts),
                    )
                # Funding settlement applies only to positions already open at the
                # event timestamp. Use UTC ISO timestamps for deterministic ordering.
                rows = self.db.execute(
                    "SELECT * FROM bot_positions WHERE symbol=? AND status='OPEN' AND opened_at<=?",
                    (symbol, ts),
                ).fetchall()
                for row in rows:
                    notional = float(row["mark_price"] or row["entry_price"]) * float(row["quantity"])
                    payment = notional * rate * (1 if row["direction"] == "LONG" else -1)
                    self.db.execute(
                        "UPDATE bot_positions SET funding_paid=funding_paid+? WHERE id=?",
                        (payment, row["id"]),
                    )
                    detail = f"rate={rate}; paid={payment}; event_id={funding_event_id or 'legacy'}"
                    self.db.execute(
                        "INSERT INTO bot_trade_events(position_id,bot_id,event,payload,created_at) VALUES(?,?,?,?,?)",
                        (row["id"], row["bot_id"], "FUNDING", detail, ts),
                    )
                self.db.commit()
                return len(rows)
            except Exception:
                self.db.rollback()
                raise


    def mark_to_market(self, bot_id: str | None = None, *, max_mark_age_seconds: int = 120,
                      now: datetime | None = None) -> dict:
        """Snapshot paper positions and flag marks that are missing, future-dated, or stale."""
        if isinstance(max_mark_age_seconds, bool) or not isinstance(max_mark_age_seconds, int) or max_mark_age_seconds < 1:
            raise ValueError("max_mark_age_seconds must be a positive integer")
        if now is not None and (not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None):
            raise ValueError("now must be timezone-aware")
        reference = (now or datetime.now(UTC)).astimezone(UTC)
        positions=self.open_positions(bot_id)
        unrealized=0.0; gross=0.0; net_exposure=0.0; stale_count=0; ages=[]
        for p in positions:
            mark=float(p['mark_price'] or p['entry_price']); qty=float(p['quantity']); entry=float(p['entry_price'])
            pnl=(mark-entry)*qty if p['direction']=='LONG' else (entry-mark)*qty
            unrealized+=pnl-float(p['entry_fee'] or 0)-float(p['funding_paid'] or 0)
            notional=mark*qty; gross+=notional; net_exposure+=notional if p['direction']=='LONG' else -notional
            mark_time=p.get('mark_updated_at')
            if not mark_time:
                stale_count += 1
                continue
            try:
                parsed=datetime.fromisoformat(mark_time.replace('Z', '+00:00'))
                parsed=parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
                age=(reference-parsed).total_seconds()
            except (TypeError, ValueError):
                stale_count += 1
                continue
            ages.append(age)
            if age < 0 or age > max_mark_age_seconds:
                stale_count += 1
        stats=self.summary(bot_id)
        return {'bot_id':bot_id,'realized_net_pnl':stats['net_pnl'],'unrealized_net_pnl':unrealized,'combined_pnl':stats['net_pnl']+unrealized,'gross_open_notional':gross,'net_directional_notional':net_exposure,'open_count':len(positions),'stale_mark_count':stale_count,'marks_fresh':stale_count == 0,'max_mark_age_seconds':max_mark_age_seconds,'oldest_mark_age_seconds':max(ages) if ages else None}

    def open_positions(self, bot_id: str | None = None) -> list[dict]:
        with self.lock:
            if bot_id is None:
                rows = self.db.execute("SELECT * FROM bot_positions WHERE status='OPEN' ORDER BY bot_id,id").fetchall()
            else:
                rows = self.db.execute("SELECT * FROM bot_positions WHERE bot_id=? AND status='OPEN' ORDER BY id",
                                      (bot_id,)).fetchall()
            return [dict(row) for row in rows]

    def summary(self, bot_id: str | None = None) -> dict:
        with self.lock:
            where, args = ("", ()) if bot_id is None else (" WHERE bot_id=?", (bot_id,))
            rows = self.db.execute("SELECT * FROM bot_positions" + where, args).fetchall()
            closed = [r for r in rows if r["status"] == "CLOSED"]
            wins = sum(1 for r in closed if r["net_pnl"] > 0)
            losses = sum(1 for r in closed if r["net_pnl"] < 0)
            net = sum(float(r["net_pnl"]) for r in closed)
            win_sum = sum(float(r["net_pnl"]) for r in closed if r["net_pnl"] > 0)
            loss_sum = sum(float(r["net_pnl"]) for r in closed if r["net_pnl"] < 0)
            ordered = sorted(closed, key=lambda r: (r["closed_at"] or "", r["id"]))
            equity, peak, max_dd = 0.0, 0.0, 0.0
            curve = []
            for trade in ordered:
                equity += float(trade["net_pnl"])
                peak = max(peak, equity)
                max_dd = max(max_dd, peak - equity)
                curve.append(equity)
            loss_avg = loss_sum / losses if losses else 0.0
            win_avg = win_sum / wins if wins else 0.0
            return {"bot_id": bot_id, "trades": len(closed), "wins": wins, "losses": losses,
                    "win_rate": wins/len(closed) if closed else 0.0,
                    "net_pnl": net, "average_trade": net/len(closed) if closed else 0.0,
                    "average_win": win_avg, "average_loss": loss_avg,
                    "expectancy": net/len(closed) if closed else 0.0,
                    "profit_factor": win_sum/abs(loss_sum) if loss_sum else (None if win_sum == 0 else float("inf")),
                    "max_drawdown_abs": max_dd, "max_drawdown_pct_of_peak": max_dd/peak if peak > 0 else 0.0,
                    "equity_curve": curve,
                    "open_positions": sum(1 for r in rows if r["status"] == "OPEN"),
                    "fees": sum(float(r["entry_fee"] or 0) + float(r["exit_fee"] or 0) for r in rows),
                    "funding_paid_net": sum(float(r["funding_paid"] or 0) for r in rows)}

    def close(self):
        with self.lock:
            self.db.close()
