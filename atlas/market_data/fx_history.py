"""Persistent timestamped FX observations using SQLite (no trading actions)."""
from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from time import time


class FXHistoryStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(str(self.path), timeout=5)
        try:
            con.execute("PRAGMA busy_timeout=5000")
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def _initialize(self):
        with self._connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("""CREATE TABLE IF NOT EXISTS fx_observations (
                id INTEGER PRIMARY KEY, source TEXT NOT NULL, market TEXT NOT NULL,
                price_toman REAL NOT NULL CHECK(price_toman > 0), source_timestamp REAL,
                received_timestamp REAL NOT NULL, basis TEXT NOT NULL DEFAULT 'unknown')""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fx_market_time ON fx_observations(market, received_timestamp)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fx_source_market_time ON fx_observations(source, market, received_timestamp)")

    def add(self, source: str, market: str, price_toman: float,
            source_timestamp: float | None = None, received_timestamp: float | None = None,
            basis: str = "unknown") -> int:
        src, pair, price = source.strip(), market.strip().upper(), float(price_toman)
        recv = float(received_timestamp if received_timestamp is not None else time())
        stamp = None if source_timestamp is None else float(source_timestamp)
        if not src or not pair:
            raise ValueError("source and market required")
        if not price > 0 or price != price or price in (float("inf"), float("-inf")):
            raise ValueError("price must be finite and positive")
        if recv <= 0 or recv != recv or recv in (float("inf"), float("-inf")):
            raise ValueError("received timestamp invalid")
        if stamp is not None and (stamp <= 0 or stamp != stamp or stamp in (float("inf"), float("-inf"))):
            raise ValueError("source timestamp invalid")
        with self._connect() as con:
            existing = con.execute("""SELECT id FROM fx_observations WHERE source=? AND market=?
                AND source_timestamp IS ? AND received_timestamp=?""", (src,pair,stamp,recv)).fetchone()
            if existing:
                return int(existing[0])
            cur = con.execute("""INSERT INTO fx_observations
                (source,market,price_toman,source_timestamp,received_timestamp,basis)
                VALUES(?,?,?,?,?,?)""", (src,pair,price,stamp,recv,str(basis)[:80]))
            return int(cur.lastrowid)

    def latest(self, source: str, market: str):
        with self._connect() as con:
            row = con.execute("""SELECT source,market,price_toman,source_timestamp,received_timestamp,basis
                FROM fx_observations WHERE source=? AND market=? ORDER BY received_timestamp DESC LIMIT 1""",
                (source.strip(),market.strip().upper())).fetchone()
        return self._dict(row) if row else None

    def range(self, market: str, since: float, until: float, source: str | None = None):
        sql = """SELECT source,market,price_toman,source_timestamp,received_timestamp,basis
            FROM fx_observations WHERE market=? AND received_timestamp BETWEEN ? AND ?"""
        args = [market.strip().upper(),float(since),float(until)]
        if source:
            sql += " AND source=?"; args.append(source.strip())
        sql += " ORDER BY received_timestamp ASC"
        with self._connect() as con:
            rows = con.execute(sql,args).fetchall()
        return [self._dict(r) for r in rows]

    def prune(self, older_than: float) -> int:
        with self._connect() as con:
            cur = con.execute("DELETE FROM fx_observations WHERE received_timestamp < ?", (float(older_than),))
            return int(cur.rowcount)

    def count(self, source: str | None = None, market: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM fx_observations WHERE 1=1"
        args = []
        if source:
            sql += " AND source=?"; args.append(source.strip())
        if market:
            sql += " AND market=?"; args.append(market.strip().upper())
        with self._connect() as con:
            return int(con.execute(sql,args).fetchone()[0])

    @staticmethod
    def _dict(row):
        return {"source":row[0],"market":row[1],"price_toman":row[2],
                "source_timestamp":row[3],"received_timestamp":row[4],"basis":row[5]}
