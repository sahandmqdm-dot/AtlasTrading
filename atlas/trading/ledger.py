"""Persistent paper trade ledger; no wallet or exchange account integration."""

import json
import sqlite3
from datetime import UTC, datetime
from functools import wraps
from math import isfinite
from pathlib import Path
from threading import RLock

from atlas.trading.models import Direction, PaperPosition, RiskParameters
from atlas.trading.risk import quantity_for_fixed_notional


def _serialized(method):
    """Serialize access to the shared SQLite connection across Streamlit reruns."""

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class PaperLedger:
    def __init__(
        self,
        database: str | Path = "runtime/paper_ledger.sqlite3",
        parameters: RiskParameters | None = None,
    ):
        self._lock = RLock()
        self.database_path = str(database)
        self.parameters = parameters or RiskParameters()
        self.parameters.validate()
        if str(database) != ":memory:":
            Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(database), timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        # Prioritize durable commits and enforce attribution foreign keys.
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS paper_positions (
                id INTEGER PRIMARY KEY,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                direction TEXT NOT NULL,
                quantity REAL NOT NULL,
                entry_price REAL NOT NULL,
                stop_loss REAL NOT NULL,
                take_profit REAL NOT NULL,
                opened_at TEXT NOT NULL,
                closed_at TEXT,
                exit_price REAL,
                fees REAL NOT NULL DEFAULT 0,
                pnl REAL,
                status TEXT NOT NULL CHECK(status IN ('OPEN', 'CLOSED')),
                signal_id TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_open_per_symbol
                ON paper_positions(symbol) WHERE status='OPEN';
            CREATE TABLE IF NOT EXISTS paper_events (
                id INTEGER PRIMARY KEY,
                position_id INTEGER,
                event TEXT,
                detail TEXT,
                created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS paper_trade_attribution (
                position_id INTEGER PRIMARY KEY REFERENCES paper_positions(id),
                snapshot_json TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );
            """
        )
        # Backward-compatible migration: legacy positions remain NULL and are not
        # assigned fabricated identifiers. SQLite enforces durable at-most-once.
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(paper_positions)")}
        if "signal_id" not in columns:
            self.db.execute("ALTER TABLE paper_positions ADD COLUMN signal_id TEXT")
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS paper_signal_id_unique "
            "ON paper_positions(signal_id) WHERE signal_id IS NOT NULL"
        )
        self.db.commit()

    @_serialized
    def open_position(
        self,
        *,
        symbol: str,
        timeframe: str,
        direction: Direction,
        price: float,
        stop_loss: float,
        take_profit: float,
        timestamp: datetime | None = None,
        signal_id: str | None = None,
    ) -> PaperPosition:
        values = (price, stop_loss, take_profit)
        try:
            valid_prices = all(
                not isinstance(value, bool) and isfinite(float(value)) and float(value) > 0
                for value in values
            )
        except (TypeError, ValueError, OverflowError):
            valid_prices = False
        if not isinstance(symbol, str) or not symbol.strip() or not valid_prices:
            raise ValueError("Invalid position inputs")
        if signal_id is not None and (
            not isinstance(signal_id, str) or not signal_id.strip() or len(signal_id.strip()) > 200
        ):
            raise ValueError("signal_id must be a non-empty string up to 200 characters")
        if not isinstance(timeframe, str) or not timeframe.strip():
            raise ValueError("Timeframe must be a non-empty string")
        if not isinstance(direction, Direction):
            raise ValueError("Direction must be LONG or SHORT")
        if timestamp is not None and (
            not isinstance(timestamp, datetime)
            or timestamp.tzinfo is None
            or timestamp.utcoffset() is None
        ):
            raise ValueError("Timestamp must be timezone-aware")
        price, stop_loss, take_profit = (float(value) for value in values)
        symbol = symbol.strip().upper()
        if direction == Direction.LONG and not stop_loss < price < take_profit:
            raise ValueError("Invalid LONG bracket")
        if direction == Direction.SHORT and not take_profit < price < stop_loss:
            raise ValueError("Invalid SHORT bracket")
        qty = quantity_for_fixed_notional(price, self.parameters)
        ts = (timestamp or datetime.now(UTC)).isoformat()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            cur = self.db.execute(
                """
                INSERT INTO paper_positions(
                    symbol, timeframe, direction, quantity, entry_price,
                    stop_loss, take_profit, opened_at, status, signal_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (symbol, timeframe, direction.value, qty, price, stop_loss, take_profit, ts,
                 signal_id.strip() if signal_id else None),
            )
            self.db.execute(
                "INSERT INTO paper_events(position_id,event,detail,created_at) VALUES(?,?,?,?)",
                (cur.lastrowid, "OPEN", f"{direction.value} qty={qty}", ts),
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        result = self.get_open_position(symbol)
        assert result is not None
        return result

    @_serialized
    def close_position(
        self, symbol: str, *, exit_price: float, timestamp: datetime | None = None
    ) -> dict:
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Symbol must be a non-empty string")
        if (
            isinstance(exit_price, bool)
            or not isinstance(exit_price, (int, float))
            or not isfinite(float(exit_price))
            or exit_price <= 0
        ):
            raise ValueError("Exit price must be finite and positive")
        if timestamp is not None and (
            not isinstance(timestamp, datetime)
            or timestamp.tzinfo is None
            or timestamp.utcoffset() is None
        ):
            raise ValueError("Timestamp must be timezone-aware")
        symbol = symbol.strip().upper()
        exit_price = float(exit_price)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute(
                "SELECT * FROM paper_positions WHERE symbol=? AND status='OPEN'", (symbol,)
            ).fetchone()
            if row is None:
                raise ValueError("No open paper position")
            direction = Direction(row["direction"])
            qty, entry = row["quantity"], row["entry_price"]
            gross = (
                (exit_price - entry) * qty
                if direction == Direction.LONG
                else (entry - exit_price) * qty
            )
            fees = (entry + exit_price) * qty * self.parameters.fee_rate
            pnl = gross - fees
            ts = (timestamp or datetime.now(UTC)).isoformat()
            cur = self.db.execute(
                """
                UPDATE paper_positions
                SET status='CLOSED', closed_at=?, exit_price=?, fees=?, pnl=?
                WHERE id=? AND status='OPEN'
                """,
                (ts, exit_price, fees, pnl, row["id"]),
            )
            if cur.rowcount != 1:
                raise RuntimeError("Position state changed during close")
            self.db.execute(
                "INSERT INTO paper_events(position_id,event,detail,created_at) VALUES(?,?,?,?)",
                (row["id"], "CLOSE", f"exit={exit_price}; fees={fees}; pnl={pnl}", ts),
            )
            result = dict(
                self.db.execute("SELECT * FROM paper_positions WHERE id=?", (row["id"],)).fetchone()
            )
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    @_serialized
    def reverse_position(
        self,
        symbol: str,
        *,
        exit_price: float,
        timeframe: str,
        direction: Direction,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        timestamp: datetime | None = None,
        signal_id: str | None = None,
    ) -> tuple[dict, PaperPosition]:
        """Atomically close the existing position and open its opposite paper position."""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Symbol must be a non-empty string")
        symbol = symbol.strip().upper()
        values = (exit_price, entry_price, stop_loss, take_profit)
        try:
            valid = all(
                not isinstance(value, bool) and isfinite(float(value)) and float(value) > 0
                for value in values
            )
        except (TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            raise ValueError("Reverse position inputs must be finite and positive")
        if signal_id is not None and (
            not isinstance(signal_id, str) or not signal_id.strip() or len(signal_id.strip()) > 200
        ):
            raise ValueError("signal_id must be a non-empty string up to 200 characters")
        if not isinstance(timeframe, str) or not timeframe.strip():
            raise ValueError("Timeframe must be a non-empty string")
        if not isinstance(direction, Direction):
            raise ValueError("Direction must be LONG or SHORT")
        if timestamp is not None and (
            not isinstance(timestamp, datetime)
            or timestamp.tzinfo is None
            or timestamp.utcoffset() is None
        ):
            raise ValueError("Timestamp must be timezone-aware")
        exit_price, entry_price, stop_loss, take_profit = map(float, values)
        if direction == Direction.LONG and not stop_loss < entry_price < take_profit:
            raise ValueError("Invalid LONG bracket")
        if direction == Direction.SHORT and not take_profit < entry_price < stop_loss:
            raise ValueError("Invalid SHORT bracket")
        qty = quantity_for_fixed_notional(entry_price, self.parameters)
        ts = (timestamp or datetime.now(UTC)).isoformat()

        self.db.execute("BEGIN IMMEDIATE")
        try:
            old = self.db.execute(
                "SELECT * FROM paper_positions WHERE symbol=? AND status='OPEN'", (symbol,)
            ).fetchone()
            if old is None:
                raise ValueError("No open paper position to reverse")
            old_direction = Direction(old["direction"])
            old_qty, old_entry = old["quantity"], old["entry_price"]
            gross = (
                (exit_price - old_entry) * old_qty
                if old_direction == Direction.LONG
                else (old_entry - exit_price) * old_qty
            )
            old_fees = (old_entry + exit_price) * old_qty * self.parameters.fee_rate
            old_pnl = gross - old_fees
            cur = self.db.execute(
                """UPDATE paper_positions
                   SET status='CLOSED', closed_at=?, exit_price=?, fees=?, pnl=?
                   WHERE id=? AND status='OPEN'""",
                (ts, exit_price, old_fees, old_pnl, old["id"]),
            )
            if cur.rowcount != 1:
                raise RuntimeError("Position state changed during reversal close")
            self.db.execute(
                "INSERT INTO paper_events(position_id,event,detail,created_at) VALUES(?,?,?,?)",
                (
                    old["id"],
                    "CLOSE",
                    f"reversal exit={exit_price}; fees={old_fees}; pnl={old_pnl}",
                    ts,
                ),
            )
            opened_cur = self.db.execute(
                """INSERT INTO paper_positions(
                    symbol,timeframe,direction,quantity,entry_price,stop_loss,take_profit,opened_at,status,signal_id
                ) VALUES(?,?,?,?,?,?,?,?, 'OPEN', ?)""",
                (symbol, timeframe, direction.value, qty, entry_price, stop_loss, take_profit, ts,
                 signal_id.strip() if signal_id else None),
            )
            opened_id = opened_cur.lastrowid
            self.db.execute(
                "INSERT INTO paper_events(position_id,event,detail,created_at) VALUES(?,?,?,?)",
                (opened_id, "OPEN", f"{direction.value} qty={qty}; reversal", ts),
            )
            closed_result = dict(
                self.db.execute("SELECT * FROM paper_positions WHERE id=?", (old["id"],)).fetchone()
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        opened_result = self.get_open_position(symbol)
        if opened_result is None:
            raise RuntimeError("Reversal transaction committed without open position")
        return closed_result, opened_result


    @_serialized
    def position_by_signal_id(self, signal_id: str) -> dict | None:
        """Return the durable paper position record associated with a signal."""
        if not isinstance(signal_id, str) or not signal_id.strip():
            raise ValueError("signal_id must be a non-empty string")
        row = self.db.execute(
            "SELECT * FROM paper_positions WHERE signal_id=?", (signal_id.strip(),)
        ).fetchone()
        return dict(row) if row else None

    @_serialized
    def get_open_position(self, symbol: str) -> PaperPosition | None:
        if not isinstance(symbol, str) or not symbol.strip():
            return None
        symbol = symbol.strip().upper()
        row = self.db.execute(
            "SELECT * FROM paper_positions WHERE symbol=? AND status='OPEN'", (symbol,)
        ).fetchone()
        if row is None:
            return None
        return PaperPosition(
            row["id"],
            row["symbol"],
            row["timeframe"],
            Direction(row["direction"]),
            row["quantity"],
            row["entry_price"],
            row["stop_loss"],
            row["take_profit"],
            datetime.fromisoformat(row["opened_at"]),
        )

    @_serialized
    def open_positions(self) -> list[PaperPosition]:
        """Return current paper positions only; no exchange/account state is queried."""
        rows = self.db.execute(
            "SELECT * FROM paper_positions WHERE status='OPEN' ORDER BY opened_at, id"
        ).fetchall()
        return [
            PaperPosition(
                row["id"],
                row["symbol"],
                row["timeframe"],
                Direction(row["direction"]),
                row["quantity"],
                row["entry_price"],
                row["stop_loss"],
                row["take_profit"],
                datetime.fromisoformat(row["opened_at"]),
            )
            for row in rows
        ]

    @_serialized
    def record_attribution(self, position_id: int, snapshot: dict) -> None:
        """Store an immutable entry snapshot for an existing paper position."""
        if isinstance(position_id, bool) or not isinstance(position_id, int) or position_id < 1:
            raise ValueError("position_id must be a positive integer")
        if not isinstance(snapshot, dict):
            raise ValueError("attribution snapshot must be a dict")
        # Reject non-JSON values and NaN/Infinity; preserve auditability.
        payload = json.dumps(snapshot, sort_keys=True, allow_nan=False)
        exists = self.db.execute(
            "SELECT 1 FROM paper_positions WHERE id=?", (position_id,)
        ).fetchone()
        if exists is None:
            raise ValueError("position id does not exist")
        timestamp = datetime.now(UTC).isoformat()
        self.db.execute(
            "INSERT INTO paper_trade_attribution(position_id,snapshot_json,recorded_at) "
            "VALUES(?,?,?) ON CONFLICT(position_id) DO NOTHING",
            (position_id, payload, timestamp),
        )
        self.db.commit()

    @_serialized
    def attribution(self, position_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT snapshot_json FROM paper_trade_attribution WHERE position_id=?",
            (position_id,),
        ).fetchone()
        return json.loads(row["snapshot_json"]) if row else None

    @_serialized
    def attribution_history(self, limit: int = 500) -> list[dict]:
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self.db.execute(
            "SELECT p.id, p.symbol, p.timeframe, p.direction, p.status, p.pnl, p.fees, "
            "a.snapshot_json FROM paper_positions p JOIN paper_trade_attribution a "
            "ON p.id=a.position_id ORDER BY p.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        output = []
        for row in rows:
            item = dict(row)
            item["attribution"] = json.loads(item.pop("snapshot_json"))
            output.append(item)
        return output

    @_serialized
    def history(self, limit: int = 500) -> list[dict]:
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self.db.execute(
            "SELECT * FROM paper_positions ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    @_serialized
    def summary(self) -> dict[str, float | int]:
        row = self.db.execute(
            """
            SELECT COUNT(*) n, COALESCE(SUM(pnl),0) pnl,
                   COALESCE(SUM(fees),0) fees
            FROM paper_positions WHERE status='CLOSED'
            """
        ).fetchone()
        wins = self.db.execute(
            "SELECT COUNT(*) FROM paper_positions WHERE status='CLOSED' AND pnl>0"
        ).fetchone()[0]
        count = row["n"]
        return {
            "closed_trades": count,
            "wins": wins,
            "win_rate": wins / count if count else 0.0,
            "realized_pnl": row["pnl"],
            "fees": row["fees"],
        }

    @_serialized
    def close(self) -> None:
        self.db.close()
