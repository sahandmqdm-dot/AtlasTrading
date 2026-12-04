"""Validated, idempotent OHLCV storage for historical research datasets."""
from __future__ import annotations
import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from atlas.market_data.base import OHLCV


class DatasetConflictError(ValueError):
    """Raised when an existing timestamp has conflicting candle contents."""



def _validate(candle: OHLCV) -> None:
    if not candle.timestamp.tzinfo or candle.timestamp.utcoffset() is None:
        raise ValueError("Candle timestamps must be timezone-aware")
    vals=[candle.open,candle.high,candle.low,candle.close,candle.volume]
    if any(not v.is_finite() for v in vals):
        raise ValueError("Candle values must be finite")
    if min(candle.open,candle.high,candle.low,candle.close)<=0 or candle.volume<0:
        raise ValueError("Prices must be positive and volume non-negative")
    if candle.high<max(candle.open,candle.close,candle.low) or candle.low>min(candle.open,candle.close,candle.high):
        raise ValueError("Inconsistent OHLC bounds")
    if not candle.symbol or not candle.timeframe or not candle.source:
        raise ValueError("Symbol, timeframe and source are required")


class OHLCVDatasetStore:
    def __init__(self, path):
        self.path=str(path)
        Path(self.path).parent.mkdir(parents=True,exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS candles(
                symbol TEXT NOT NULL, timeframe TEXT NOT NULL, timestamp TEXT NOT NULL,
                open TEXT NOT NULL, high TEXT NOT NULL, low TEXT NOT NULL, close TEXT NOT NULL,
                volume TEXT NOT NULL, source TEXT NOT NULL,
                PRIMARY KEY(symbol,timeframe,timestamp))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_candles_lookup ON candles(symbol,timeframe,timestamp)")
            db.execute("""CREATE TABLE IF NOT EXISTS candle_conflicts(
                symbol TEXT NOT NULL, timeframe TEXT NOT NULL, timestamp TEXT NOT NULL,
                source TEXT NOT NULL, stored_payload TEXT NOT NULL, incoming_payload TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, occurrences INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(symbol,timeframe,timestamp,source,stored_payload,incoming_payload))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_candle_conflicts_lookup ON candle_conflicts(symbol,timeframe,source,timestamp)")
            db.execute("""CREATE TABLE IF NOT EXISTS funding_rates(
                symbol TEXT NOT NULL, timestamp TEXT NOT NULL, funding_rate TEXT NOT NULL,
                source TEXT NOT NULL, PRIMARY KEY(symbol,timestamp))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_funding_lookup ON funding_rates(symbol,timestamp)")
            # Source-aware table: two venues may settle the same symbol at the same instant.
            db.execute("""CREATE TABLE IF NOT EXISTS funding_settlements(
                symbol TEXT NOT NULL, timestamp TEXT NOT NULL, funding_rate TEXT NOT NULL,
                source TEXT NOT NULL, receive_ts TEXT,
                PRIMARY KEY(symbol,timestamp,source))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_funding_settlements_lookup ON funding_settlements(symbol,source,timestamp)")
            # One-time, non-destructive migration from the legacy (symbol,timestamp) table.
            db.execute("""INSERT OR IGNORE INTO funding_settlements
                (symbol,timestamp,funding_rate,source,receive_ts)
                SELECT symbol,timestamp,funding_rate,source,NULL FROM funding_rates""")
            db.execute("""CREATE TABLE IF NOT EXISTS order_book_snapshots(
                symbol TEXT NOT NULL, timestamp TEXT NOT NULL, best_bid TEXT NOT NULL,
                best_ask TEXT NOT NULL, bid_size TEXT NOT NULL, ask_size TEXT NOT NULL,
                mid_price TEXT NOT NULL, spread_bps TEXT NOT NULL, source TEXT NOT NULL,
                PRIMARY KEY(symbol,timestamp,source))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_orderbook_lookup ON order_book_snapshots(symbol,timestamp)")
            db.execute("""CREATE TABLE IF NOT EXISTS order_book_levels(
                symbol TEXT NOT NULL, timestamp TEXT NOT NULL, source TEXT NOT NULL,
                side TEXT NOT NULL CHECK(side IN ('bid','ask')), level INTEGER NOT NULL,
                price TEXT NOT NULL, quantity TEXT NOT NULL,
                PRIMARY KEY(symbol,timestamp,source,side,level),
                UNIQUE(symbol,timestamp,source,side,price))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_orderbook_levels_lookup ON order_book_levels(symbol,timestamp,source)")
            # Provenance gate for executable Futures depth. Legacy/spot L2 rows
            # remain queryable for research but are not authorized by default.
            db.execute("""CREATE TABLE IF NOT EXISTS futures_l2_snapshot_metadata(
                symbol TEXT NOT NULL, exchange_ts TEXT NOT NULL, receive_ts TEXT NOT NULL,
                source TEXT NOT NULL, processing_ts TEXT NOT NULL, snapshot_mode TEXT NOT NULL,
                sequence_quality TEXT NOT NULL, exchange_age_seconds REAL NOT NULL,
                market_scope TEXT NOT NULL,
                execution_authorized INTEGER NOT NULL CHECK(execution_authorized IN (0,1)),
                PRIMARY KEY(symbol,exchange_ts,source))""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_futures_l2_meta_lookup
                ON futures_l2_snapshot_metadata(symbol,source,exchange_ts,execution_authorized)""")

    def _connect(self):
        db=sqlite3.connect(self.path,timeout=10)
        db.execute("PRAGMA foreign_keys=ON")
        return db


    def add_candles(self, candles):
        rows=list(candles)
        for c in rows:_validate(c)
        seen={}
        for c in rows:
            key=(c.symbol.upper(),c.timeframe,c.timestamp.astimezone(UTC).isoformat())
            value=tuple(str(x) for x in (c.open,c.high,c.low,c.close,c.volume,c.source))
            if key in seen and seen[key]!=value:raise DatasetConflictError("Conflicting duplicate timestamp in batch")
            seen[key]=value
        added=0
        with self._connect() as db:
            for c in rows:
                key=(c.symbol.upper(),c.timeframe,c.timestamp.astimezone(UTC).isoformat())
                value=(key[0],key[1],key[2],str(c.open),str(c.high),str(c.low),str(c.close),str(c.volume),str(c.source))
                old=db.execute("SELECT open,high,low,close,volume,source FROM candles WHERE symbol=? AND timeframe=? AND timestamp=?",key).fetchone()
                if old:
                    if tuple(old)!=value[3:]:raise DatasetConflictError(f"Stored candle conflict at {key[2]}")
                    continue
                db.execute("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",value)
                added+=1
        return added

    def add_candles_resilient(self, candles):
        """Persist a batch while isolating revised candles into a durable quarantine."""
        rows=list(candles)
        if not rows:
            return 0, []
        first=rows[0]
        if any((row.symbol.upper(),row.timeframe,row.source.lower()) !=
               (first.symbol.upper(),first.timeframe,first.source.lower()) for row in rows):
            raise ValueError("resilient candle batches must contain one symbol, timeframe and source")
        quarantined=self.quarantined_candle_timestamps(
            first.symbol, first.timeframe, first.source, [row.timestamp for row in rows]
        )
        conflicts=set()
        pending=[row for row in rows if row.timestamp.astimezone(UTC).isoformat() not in quarantined]

        def persist(batch):
            try:
                return self.add_candles(batch)
            except DatasetConflictError:
                if len(batch)==1:
                    self.record_candle_conflict(batch[0])
                    conflicts.add(batch[0].timestamp.astimezone(UTC).isoformat())
                    return 0
                middle=len(batch)//2
                return persist(batch[:middle])+persist(batch[middle:])

        inserted=persist(pending) if pending else 0
        return inserted, sorted(conflicts)

    def record_candle_conflict(self, candle):
        """Quarantine an exchange revision without overwriting the original OHLCV row."""
        _validate(candle)
        key=(candle.symbol.upper(),candle.timeframe,candle.timestamp.astimezone(UTC).isoformat())
        incoming=(str(candle.open),str(candle.high),str(candle.low),str(candle.close),str(candle.volume),str(candle.source))
        with self._connect() as db:
            stored=db.execute(
                "SELECT open,high,low,close,volume,source FROM candles WHERE symbol=? AND timeframe=? AND timestamp=?",key
            ).fetchone()
            if stored is None:
                raise ValueError("cannot quarantine a candle conflict without the original stored row")
            if tuple(stored)==incoming:
                return False
            now=datetime.now(UTC).isoformat()
            stored_payload=json.dumps(list(stored),separators=(",",":"))
            incoming_payload=json.dumps(list(incoming),separators=(",",":"))
            db.execute(
                """INSERT INTO candle_conflicts
                   (symbol,timeframe,timestamp,source,stored_payload,incoming_payload,first_seen,last_seen,occurrences)
                   VALUES(?,?,?,?,?,?,?,?,1)
                   ON CONFLICT(symbol,timeframe,timestamp,source,stored_payload,incoming_payload)
                   DO UPDATE SET last_seen=excluded.last_seen,occurrences=candle_conflicts.occurrences+1""",
                (key[0],key[1],key[2],str(candle.source),stored_payload,incoming_payload,now,now),
            )
        return True

    def quarantined_candle_timestamps(self, symbol, timeframe, source, timestamps):
        """Return quarantined UTC timestamp strings for a bounded collector batch."""
        values=sorted({stamp.astimezone(UTC).isoformat() for stamp in timestamps})
        if not values:
            return set()
        found=set()
        with self._connect() as db:
            for offset in range(0,len(values),400):
                batch=values[offset:offset+400]
                marks=",".join("?" for _ in batch)
                rows=db.execute(
                    f"SELECT timestamp FROM candle_conflicts WHERE symbol=? AND timeframe=? AND source=? AND timestamp IN ({marks})",
                    (symbol.upper(),timeframe,source.lower(),*batch),
                ).fetchall()
                found.update(row[0] for row in rows)
        return found

    def get_candles(self,symbol,timeframe,limit=None):
        query=("SELECT c.timestamp,c.open,c.high,c.low,c.close,c.volume,c.source FROM candles c "
               "WHERE c.symbol=? AND c.timeframe=? AND NOT EXISTS ("
               "SELECT 1 FROM candle_conflicts q WHERE q.symbol=c.symbol AND q.timeframe=c.timeframe "
               "AND q.timestamp=c.timestamp AND q.source=c.source) ORDER BY c.timestamp ASC")
        args=[symbol.upper(),timeframe]
        if limit is not None:
            if isinstance(limit,bool) or not isinstance(limit,int) or limit<1:raise ValueError("limit must be positive integer")
            query=("SELECT * FROM (SELECT c.timestamp,c.open,c.high,c.low,c.close,c.volume,c.source FROM candles c "
                   "WHERE c.symbol=? AND c.timeframe=? AND NOT EXISTS (SELECT 1 FROM candle_conflicts q "
                   "WHERE q.symbol=c.symbol AND q.timeframe=c.timeframe AND q.timestamp=c.timestamp AND q.source=c.source) "
                   "ORDER BY c.timestamp DESC LIMIT ?) ORDER BY timestamp ASC")
            args.append(limit)
        with self._connect() as db:rows=db.execute(query,args).fetchall()
        return [OHLCV(datetime.fromisoformat(t),Decimal(o),Decimal(h),Decimal(l),Decimal(c),Decimal(v),symbol.upper(),timeframe,source) for t,o,h,l,c,v,source in rows]

    def add_funding_rates(self, rows):
        """Persist realized settlements idempotently per venue; retain optional receive time."""
        from math import isfinite
        normalized = []
        seen = {}
        for row in rows:
            symbol = str(row["symbol"]).strip().upper()
            timestamp = row["timestamp"]
            rate = float(row["funding_rate"])
            source = str(row["source"]).strip().lower()
            receive_ts = row.get("receive_ts")
            if not symbol or not source or timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("Funding symbol, source and timezone-aware timestamp are required")
            if not isfinite(rate):
                raise ValueError("Funding rate must be finite")
            if receive_ts is not None and (receive_ts.tzinfo is None or receive_ts.utcoffset() is None):
                raise ValueError("Funding receive_ts must be timezone-aware")
            key = (symbol, timestamp.astimezone(UTC).isoformat(), source)
            value = (str(rate), receive_ts.astimezone(UTC).isoformat() if receive_ts else None)
            if key in seen and seen[key] != value:
                raise DatasetConflictError("Conflicting funding settlement in batch")
            seen[key] = value
            normalized.append((*key, value[0], value[1]))
        added = 0
        with self._connect() as db:
            for symbol, timestamp, source, rate, receive_ts in normalized:
                old = db.execute(
                    "SELECT funding_rate,receive_ts FROM funding_settlements "
                    "WHERE symbol=? AND timestamp=? AND source=?",
                    (symbol, timestamp, source),
                ).fetchone()
                if old:
                    if old[0] != rate:
                        raise DatasetConflictError(
                            f"Stored funding conflict at {timestamp} from {source}"
                        )
                    # Re-observation of the same settlement is idempotent; retain the
                    # latest receive timestamp as a heartbeat, not as settlement data.
                    if receive_ts is not None and old[1] != receive_ts:
                        db.execute(
                            "UPDATE funding_settlements SET receive_ts=? "
                            "WHERE symbol=? AND timestamp=? AND source=?",
                            (receive_ts, symbol, timestamp, source),
                        )
                    continue
                db.execute(
                    "INSERT INTO funding_settlements VALUES(?,?,?,?,?)",
                    (symbol, timestamp, rate, source, receive_ts),
                )
                added += 1
        return added

    def get_funding_rates(self, symbol, *, start=None, end=None, source=None):
        """Return realized rates; require an explicit venue when sources are ambiguous."""
        clauses = ["symbol=?"]
        args = [symbol.upper()]
        if start is not None:
            if start.tzinfo is None or start.utcoffset() is None:
                raise ValueError("start must be timezone-aware")
            clauses.append("timestamp>=?"); args.append(start.astimezone(UTC).isoformat())
        if end is not None:
            if end.tzinfo is None or end.utcoffset() is None:
                raise ValueError("end must be timezone-aware")
            clauses.append("timestamp<=?"); args.append(end.astimezone(UTC).isoformat())
        if source is not None:
            source = str(source).strip().lower()
            if not source:
                raise ValueError("source must be non-empty when supplied")
            clauses.append("source=?"); args.append(source)
        where = " AND ".join(clauses)
        with self._connect() as db:
            if source is None:
                sources = db.execute(
                    f"SELECT DISTINCT source FROM funding_settlements WHERE {where}", args
                ).fetchall()
                if len(sources) > 1:
                    raise ValueError(
                        f"Funding history for {symbol.upper()} contains multiple venues; "
                        "pass source= explicitly to avoid mixing settlement series"
                    )
            rows = db.execute(
                f"SELECT timestamp,funding_rate FROM funding_settlements WHERE {where} "
                "ORDER BY timestamp", args
            ).fetchall()
        return {timestamp: float(rate) for timestamp, rate in rows}

    def funding_manifest(self, symbol, *, source=None):
        clauses = ["symbol=?"]
        args = [symbol.upper()]
        if source is not None:
            source = str(source).strip().lower()
            if not source:
                raise ValueError("source must be non-empty when supplied")
            clauses.append("source=?"); args.append(source)
        where = " AND ".join(clauses)
        with self._connect() as db:
            row = db.execute(
                f"SELECT COUNT(*),MIN(timestamp),MAX(timestamp),COUNT(DISTINCT source) "
                f"FROM funding_settlements WHERE {where}", args
            ).fetchone()
            sources = db.execute(
                f"SELECT DISTINCT source FROM funding_settlements WHERE {where} ORDER BY source",
                args,
            ).fetchall()
        return {"symbol": symbol.upper(), "count": row[0], "first_timestamp": row[1],
                "last_timestamp": row[2], "sources": [x[0] for x in sources],
                "source": source}

    def add_order_book_snapshot(self, row):
        """Persist one timestamped top-of-book snapshot; reject invalid/crossed books."""
        from math import isfinite
        symbol = str(row["symbol"]).strip().upper()
        timestamp = row["timestamp"]
        source = str(row["source"]).strip().lower()
        fields = [float(row[key]) for key in ("best_bid", "best_ask", "bid_size", "ask_size", "mid_price", "spread_bps")]
        bid, ask, bid_size, ask_size, mid, spread = fields
        if not symbol or not source or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Order-book symbol, source and timezone-aware timestamp are required")
        if any(not isfinite(value) or value <= 0 for value in fields) or bid >= ask:
            raise ValueError("Order-book prices, sizes and spread must be finite and positive; bid must be below ask")
        calculated_mid = (bid + ask) / 2
        calculated_spread = (ask - bid) / calculated_mid * 10000
        if abs(mid - calculated_mid) > max(1e-8, calculated_mid * 1e-8) or abs(spread - calculated_spread) > 1e-6:
            raise ValueError("Order-book derived mid/spread does not match bid/ask")
        values = (symbol, timestamp.astimezone(UTC).isoformat(), *(str(x) for x in fields), source)
        with self._connect() as db:
            old = db.execute(
                "SELECT best_bid,best_ask,bid_size,ask_size,mid_price,spread_bps FROM order_book_snapshots WHERE symbol=? AND timestamp=? AND source=?",
                (symbol, values[1], source),
            ).fetchone()
            if old:
                if tuple(old) != values[2:8]:
                    raise DatasetConflictError("Conflicting order-book snapshot at existing timestamp")
                return False
            db.execute("INSERT INTO order_book_snapshots VALUES(?,?,?,?,?,?,?,?,?)", values)
        return True

    def add_order_book_levels(self, row):
        """Persist a complete normalized L2 snapshot without lossy level collapse."""
        from math import isfinite
        symbol = str(row["symbol"]).strip().upper()
        source = str(row["source"]).strip().lower()
        timestamp = row["timestamp"]
        if not symbol or not source or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("L2 symbol, source and timezone-aware timestamp are required")
        normalized = {}
        for side in ("bid", "ask"):
            raw = row.get("bids" if side == "bid" else "asks")
            if not isinstance(raw, (list, tuple)) or not raw:
                raise ValueError(f"L2 {side} levels must be a non-empty sequence")
            levels = []
            seen_prices = set()
            for level in raw:
                if not isinstance(level, (list, tuple)) or len(level) != 2:
                    raise ValueError("Each L2 level must contain price and quantity")
                price, quantity = float(level[0]), float(level[1])
                if not isfinite(price) or not isfinite(quantity) or price <= 0 or quantity <= 0:
                    raise ValueError("L2 prices and quantities must be finite and positive")
                if price in seen_prices:
                    raise ValueError("Duplicate price level in L2 side")
                seen_prices.add(price)
                levels.append((price, quantity))
            prices = [item[0] for item in levels]
            if side == "bid" and any(a <= b for a, b in zip(prices, prices[1:])):
                raise ValueError("L2 bids must be strictly descending")
            if side == "ask" and any(a >= b for a, b in zip(prices, prices[1:])):
                raise ValueError("L2 asks must be strictly ascending")
            normalized[side] = levels
        if normalized["bid"][0][0] >= normalized["ask"][0][0]:
            raise ValueError("L2 best bid must be below best ask")
        stamp = timestamp.astimezone(UTC).isoformat()
        values = []
        for side in ("bid", "ask"):
            for index, (price, quantity) in enumerate(normalized[side]):
                values.append((symbol, stamp, source, side, index, str(price), str(quantity)))
        with self._connect() as db:
            existing = db.execute(
                "SELECT side,level,price,quantity FROM order_book_levels WHERE symbol=? AND timestamp=? AND source=? ORDER BY side,level",
                (symbol, stamp, source),
            ).fetchall()
            if existing:
                expected = sorted((v[3], v[4], v[5], v[6]) for v in values)
                if existing != expected:
                    raise DatasetConflictError("Conflicting L2 snapshot at existing timestamp")
                return False
            db.executemany("INSERT INTO order_book_levels VALUES(?,?,?,?,?,?,?)", values)
        return True

    def add_order_book_l2_snapshot(self, row):
        """Atomically persist normalized L2 levels and their top-of-book projection."""
        from math import isfinite
        symbol = str(row["symbol"]).strip().upper()
        source = str(row["source"]).strip().lower()
        timestamp = row["timestamp"]
        if not symbol or not source or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("L2 symbol, source and timezone-aware timestamp are required")
        normalized = {}
        for side in ("bid", "ask"):
            raw = row.get("bids" if side == "bid" else "asks")
            if not isinstance(raw, (list, tuple)) or not raw:
                raise ValueError(f"L2 {side} levels must be a non-empty sequence")
            levels, seen = [], set()
            for level in raw:
                if not isinstance(level, (list, tuple)) or len(level) != 2:
                    raise ValueError("Each L2 level must contain price and quantity")
                price, quantity = float(level[0]), float(level[1])
                if not isfinite(price) or not isfinite(quantity) or price <= 0 or quantity <= 0 or price in seen:
                    raise ValueError("L2 prices and quantities must be unique, finite and positive")
                seen.add(price); levels.append((price, quantity))
            prices = [x[0] for x in levels]
            if side == "bid" and any(a <= b for a, b in zip(prices, prices[1:])):
                raise ValueError("L2 bids must be strictly descending")
            if side == "ask" and any(a >= b for a, b in zip(prices, prices[1:])):
                raise ValueError("L2 asks must be strictly ascending")
            normalized[side] = levels
        bid, ask = normalized["bid"][0], normalized["ask"][0]
        if bid[0] >= ask[0]:
            raise ValueError("L2 best bid must be below best ask")
        mid = (bid[0] + ask[0]) / 2
        spread = (ask[0] - bid[0]) / mid * 10000
        stamp = timestamp.astimezone(UTC).isoformat()
        top_values = (symbol, stamp, str(bid[0]), str(ask[0]), str(bid[1]), str(ask[1]),
                      str(mid), str(spread), source)
        level_values = [(symbol, stamp, source, side, index, str(price), str(quantity))
                        for side in ("bid", "ask") for index, (price, quantity) in enumerate(normalized[side])]
        with self._connect() as db:
            old_levels = db.execute(
                "SELECT side,level,price,quantity FROM order_book_levels WHERE symbol=? AND timestamp=? AND source=? ORDER BY side,level",
                (symbol, stamp, source)).fetchall()
            expected_levels = sorted((v[3], v[4], v[5], v[6]) for v in level_values)
            if old_levels and old_levels != expected_levels:
                raise DatasetConflictError("Conflicting L2 snapshot at existing timestamp")
            old_top = db.execute(
                "SELECT best_bid,best_ask,bid_size,ask_size,mid_price,spread_bps FROM order_book_snapshots WHERE symbol=? AND timestamp=? AND source=?",
                (symbol, stamp, source)).fetchone()
            if old_top and tuple(old_top) != top_values[2:8]:
                raise DatasetConflictError("Conflicting top-of-book projection at existing timestamp")
            if not old_levels:
                db.executemany("INSERT INTO order_book_levels VALUES(?,?,?,?,?,?,?)", level_values)
            if not old_top:
                db.execute("INSERT INTO order_book_snapshots VALUES(?,?,?,?,?,?,?,?,?)", top_values)
        return not bool(old_levels and old_top)

    def get_order_book_levels(self, symbol, *, start=None, end=None, source=None,
                              require_execution_authorized=False):
        query = "SELECT l.timestamp,l.source,l.side,l.level,l.price,l.quantity FROM order_book_levels l WHERE l.symbol=?"
        args = [symbol.upper()]
        if require_execution_authorized:
            # Strict replay accepts only snapshots whose separate provenance record
            # explicitly authorizes this exact Futures source and exchange timestamp.
            query += " AND EXISTS (SELECT 1 FROM futures_l2_snapshot_metadata m "
            query += "WHERE m.symbol=l.symbol AND m.exchange_ts=l.timestamp AND m.source=l.source "
            query += "AND m.execution_authorized=1 AND m.market_scope='FUTURES_LINEAR_USDT_PERPETUAL')"
        for bound, operator in ((start, ">="), (end, "<=")):
            if bound is not None:
                if bound.tzinfo is None or bound.utcoffset() is None:
                    raise ValueError("L2 query bounds must be timezone-aware")
                query += f" AND l.timestamp{operator}?"; args.append(bound.astimezone(UTC).isoformat())
        if source is not None:
            query += " AND l.source=?"; args.append(str(source).lower())
        query += " ORDER BY l.timestamp,l.source,l.side,l.level"
        with self._connect() as db:
            rows = db.execute(query, args).fetchall()
        snapshots = {}
        for stamp, provenance, side, level, price, quantity in rows:
            key = (stamp, provenance)
            item = snapshots.setdefault(key, {"symbol": symbol.upper(), "timestamp": datetime.fromisoformat(stamp),
                                                "source": provenance, "bids": [], "asks": []})
            item["bids" if side == "bid" else "asks"].append([float(price), float(quantity)])
        return list(snapshots.values())

    def get_order_book_snapshots(self, symbol, *, start=None, end=None, source=None):
        query = "SELECT timestamp,best_bid,best_ask,bid_size,ask_size,mid_price,spread_bps,source FROM order_book_snapshots WHERE symbol=?"
        args = [symbol.upper()]
        for bound, operator in ((start, ">="), (end, "<=")):
            if bound is not None:
                if bound.tzinfo is None or bound.utcoffset() is None:
                    raise ValueError("Order-book query bounds must be timezone-aware")
                query += f" AND timestamp{operator}?"; args.append(bound.astimezone(UTC).isoformat())
        if source is not None:
            normalized_source = str(source).strip().lower()
            if not normalized_source:
                raise ValueError("source must be a non-empty provider identifier")
            query += " AND source=?"; args.append(normalized_source)
        query += " ORDER BY timestamp"
        with self._connect() as db:
            rows = db.execute(query, args).fetchall()
        keys = ("best_bid", "best_ask", "bid_size", "ask_size", "mid_price", "spread_bps")
        return [{"timestamp": datetime.fromisoformat(row[0]), **dict(zip(keys, map(float, row[1:7]))), "source": row[7]} for row in rows]

    def snapshot(self, symbol, timeframe, *, retrieved_at=None):
        """Create a deterministic provenance snapshot from the stored OHLCV rows."""
        from atlas.research.dataset_snapshot import build_dataset_snapshot
        return build_dataset_snapshot(self.get_candles(symbol, timeframe), retrieved_at=retrieved_at)

    def manifest(self,symbol,timeframe):
        with self._connect() as db:
            row=db.execute("SELECT COUNT(*),MIN(timestamp),MAX(timestamp),COUNT(DISTINCT c.source) FROM candles c WHERE c.symbol=? AND c.timeframe=? AND NOT EXISTS (SELECT 1 FROM candle_conflicts q WHERE q.symbol=c.symbol AND q.timeframe=c.timeframe AND q.timestamp=c.timestamp AND q.source=c.source)",(symbol.upper(),timeframe)).fetchone()
            sources=db.execute("SELECT DISTINCT c.source FROM candles c WHERE c.symbol=? AND c.timeframe=? AND NOT EXISTS (SELECT 1 FROM candle_conflicts q WHERE q.symbol=c.symbol AND q.timeframe=c.timeframe AND q.timestamp=c.timestamp AND q.source=c.source) ORDER BY c.source",(symbol.upper(),timeframe)).fetchall()
        return {"symbol":symbol.upper(),"timeframe":timeframe,"count":row[0],"first_timestamp":row[1],"last_timestamp":row[2],"sources":[x[0] for x in sources]}
