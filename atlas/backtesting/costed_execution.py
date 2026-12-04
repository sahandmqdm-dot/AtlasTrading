"""Quote-executable, source-isolated Futures walk-forward replay.

Research only. No exchange client, order endpoint, ledger mutation or dispatcher.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction, RiskParameters
from atlas.trading.signals import generate_signal

FUTURES_SCOPE = "FUTURES_LINEAR_USDT_PERPETUAL"


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _timeframe_seconds(value: str) -> int:
    import re
    match = re.fullmatch(r"(\d+)([mhd])", str(value).strip().lower())
    if not match:
        raise ValueError("unsupported timeframe")
    amount = int(match.group(1))
    if amount <= 0:
        raise ValueError("timeframe must be positive")
    return amount * {"m": 60, "h": 3600, "d": 86400}[match.group(2)]


def _iso(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return _utc(value, "timestamp")
    return _utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")), "timestamp")


def _fingerprint(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ExecutableQuote:
    exchange_ts: datetime
    receive_ts: datetime
    best_bid: float
    best_ask: float
    bid_size: float
    ask_size: float
    source: str
    sequence_quality: str = "SEQUENCE_CONTIGUOUS"
    market_scope: str = FUTURES_SCOPE
    execution_authorized: bool = True
    exchange_age_seconds: float = 0.0
    symbol: str = ""
    bid_levels: tuple[tuple[float, float], ...] = ()
    ask_levels: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True, slots=True)
class RealizedFunding:
    timestamp: datetime
    rate: float
    source: str
    symbol: str = ""


@dataclass(frozen=True, slots=True)
class MarkPrice:
    timestamp: datetime
    price: float
    source: str
    quality_status: str = "FRESH"
    symbol: str = ""


@dataclass(frozen=True, slots=True)
class CostedReplayConfig:
    fixed_quote_notional: float = 100.0
    fee_bps_per_side: float = 5.0
    slippage_bps_per_side: float = 2.0
    max_top_book_participation: float = 0.10
    decision_latency_seconds: float = 1.0
    max_quote_age_seconds: float = 5.0
    max_clock_skew_seconds: float = 10.0
    max_mark_age_seconds: float = 180.0
    max_quote_gap_seconds: float = 30.0
    train_bars: int = 120
    test_bars: int = 30
    step_bars: int = 30
    fee_verified: bool = False
    slippage_calibrated: bool = False
    funding_coverage_verified: bool = False
    require_full_depth: bool = True

    def validate(self) -> None:
        numeric = (
            self.fixed_quote_notional, self.fee_bps_per_side, self.slippage_bps_per_side,
            self.max_top_book_participation, self.decision_latency_seconds,
            self.max_quote_age_seconds, self.max_clock_skew_seconds,
            self.max_mark_age_seconds, self.max_quote_gap_seconds,
        )
        if any(isinstance(x, bool) or not math.isfinite(float(x)) for x in numeric):
            raise ValueError("costed replay parameters must be finite numbers")
        if self.fixed_quote_notional <= 0 or self.fee_bps_per_side < 0 or self.slippage_bps_per_side < 0:
            raise ValueError("notional must be positive and costs non-negative")
        if not 0 < self.max_top_book_participation <= 1:
            raise ValueError("top-book participation must be in (0,1]")
        if min(self.decision_latency_seconds, self.max_quote_age_seconds,
               self.max_clock_skew_seconds, self.max_mark_age_seconds,
               self.max_quote_gap_seconds) <= 0:
            raise ValueError("latency and freshness limits must be positive")
        if self.train_bars < 60 or self.test_bars < 10 or self.step_bars < self.test_bars:
            raise ValueError("require train>=60, test>=10 and non-overlapping step>=test")


@dataclass(frozen=True, slots=True)
class CostedTrade:
    side: str
    entry_time: str
    exit_time: str
    entry_quote_time: str
    exit_quote_time: str
    entry_receive_time: str
    exit_receive_time: str
    entry_price: float
    exit_price: float
    quantity: float
    gross_pnl: float
    fees: float
    funding: float
    net_pnl: float
    entry_spread_bps: float
    exit_spread_bps: float
    fee_bps_per_side: float
    slippage_bps_per_side: float
    funding_settlements: int
    exit_reason: str
    entry_depth_impact_bps: float = 0.0
    exit_depth_impact_bps: float = 0.0


def _validate_inputs(candles, quotes, funding, marks, *, candle_source, quote_source, funding_source, mark_source, config):
    if not candles:
        raise ValueError("OHLCV data is required")
    if not all(isinstance(row, OHLCV) for row in candles):
        raise ValueError("all candles must be OHLCV")
    rows = list(candles)
    symbol, timeframe = rows[0].symbol, rows[0].timeframe
    if any(x.symbol != symbol or x.timeframe != timeframe or x.source.lower() != candle_source for x in rows):
        raise ValueError("mixed symbol/timeframe/source candles")
    interval = _timeframe_seconds(timeframe)
    for row in rows:
        _utc(row.timestamp, "candle timestamp")
        values = [float(row.open), float(row.high), float(row.low), float(row.close), float(row.volume)]
        if not all(math.isfinite(x) for x in values) or min(values[:4]) <= 0 or values[4] < 0:
            raise ValueError("invalid OHLCV numeric values")
        if float(row.high) < max(float(row.open), float(row.close), float(row.low)):
            raise ValueError("invalid candle high")
        if float(row.low) > min(float(row.open), float(row.close), float(row.high)):
            raise ValueError("invalid candle low")
    for left, right in zip(rows, rows[1:]):
        delta = (right.timestamp - left.timestamp).total_seconds()
        if delta != interval:
            raise ValueError("candles must be strictly ordered and gap-free")

    # Validate raw stream ordering before quality filtering. Otherwise an invalid
    # depth row could hide an exchange-time regression in the source sequence.
    ordered_source_quotes = [q for q in quotes
                             if q.source.lower() == quote_source and q.symbol.upper() == symbol
                             and q.market_scope == FUTURES_SCOPE and q.execution_authorized is True]
    for left, right in zip(ordered_source_quotes, ordered_source_quotes[1:]):
        left_receive, right_receive = _utc(left.receive_ts, "quote receive_ts"), _utc(right.receive_ts, "quote receive_ts")
        left_exchange, right_exchange = _utc(left.exchange_ts, "quote exchange_ts"), _utc(right.exchange_ts, "quote exchange_ts")
        if right_receive <= left_receive or right_exchange <= left_exchange:
            raise ValueError("quote timestamps must be strictly increasing in exchange and receive time")

    valid_quotes = []
    for q in quotes:
        exchange_ts = _utc(q.exchange_ts, "quote exchange_ts")
        receive_ts = _utc(q.receive_ts, "quote receive_ts")
        if q.source.lower() != quote_source or q.symbol.upper() != symbol:
            raise ValueError("mixed quote venue/source/symbol")
        if q.market_scope != FUTURES_SCOPE or q.execution_authorized is not True:
            continue
        if q.sequence_quality != "SEQUENCE_CONTIGUOUS":
            continue
        values = (q.best_bid, q.best_ask, q.bid_size, q.ask_size, q.exchange_age_seconds)
        if not all(math.isfinite(float(x)) for x in values):
            continue
        if min(q.best_bid, q.best_ask, q.bid_size, q.ask_size) <= 0 or q.best_ask <= q.best_bid:
            continue
        if abs(q.exchange_age_seconds) > config.max_clock_skew_seconds:
            continue
        if abs((receive_ts - exchange_ts).total_seconds()) > config.max_clock_skew_seconds:
            continue
        if config.require_full_depth:
            if not q.bid_levels or not q.ask_levels:
                continue
            if (abs(q.bid_levels[0][0] - q.best_bid) > max(1e-10, q.best_bid * 1e-9)
                    or abs(q.ask_levels[0][0] - q.best_ask) > max(1e-10, q.best_ask * 1e-9)):
                continue
            if any(not math.isfinite(p) or not math.isfinite(z) or p <= 0 or z <= 0
                   for levels in (q.bid_levels, q.ask_levels) for p, z in levels):
                continue
            if any(a[0] <= b[0] for a, b in zip(q.bid_levels, q.bid_levels[1:])):
                continue
            if any(a[0] >= b[0] for a, b in zip(q.ask_levels, q.ask_levels[1:])):
                continue
        valid_quotes.append(q)
    if len({q.receive_ts for q in valid_quotes}) != len(valid_quotes):
        raise ValueError("duplicate quote receive timestamps")
    if len({q.exchange_ts for q in valid_quotes}) != len(valid_quotes):
        raise ValueError("duplicate quote exchange timestamps")
    for left, right in zip(valid_quotes, valid_quotes[1:]):
        if right.receive_ts <= left.receive_ts or right.exchange_ts <= left.exchange_ts:
            raise ValueError("quote timestamps must be strictly increasing in exchange and receive time")

    valid_funding = list(funding)
    for event in valid_funding:
        if event.source.lower() != funding_source or event.symbol.upper() != symbol:
            raise ValueError("mixed funding venue/source/symbol")
        _utc(event.timestamp, "funding timestamp")
        if not math.isfinite(event.rate):
            raise ValueError("invalid funding rate")
    if any(b.timestamp <= a.timestamp for a, b in zip(valid_funding, valid_funding[1:])):
        raise ValueError("funding settlements must be strictly ordered and unique")

    valid_marks = list(marks)
    for mark in valid_marks:
        if mark.source.lower() != mark_source or mark.symbol.upper() != symbol:
            raise ValueError("mixed mark-price venue/source/symbol")
        _utc(mark.timestamp, "mark timestamp")
        if mark.quality_status != "FRESH" or not math.isfinite(mark.price) or mark.price <= 0:
            raise ValueError("invalid or non-fresh mark price")
    if any(b.timestamp <= a.timestamp for a, b in zip(valid_marks, valid_marks[1:])):
        raise ValueError("mark prices must be strictly ordered and unique")
    return rows, valid_quotes, valid_funding, valid_marks, interval, symbol, timeframe


def load_costed_market_data(
    database_path: str | Path, symbol: str, *, timeframe: str = "1m",
    candle_source: str = "bitget", quote_source: str = "bitget_linear_ws",
    funding_source: str = "bitget", mark_source: str = "bitget",
) -> dict:
    """Load exact-source, read-only Futures candles, authorized L2 and Mark/Funding rows."""
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    symbol = str(symbol).strip().upper()
    if not symbol:
        raise ValueError("symbol is required")
    uri = f"file:{path.as_posix()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=15) as db:
        db.execute("PRAGMA query_only=ON")
        has_conflict_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='candle_conflicts'"
        ).fetchone() is not None
        conflict_filter = (
            " AND NOT EXISTS (SELECT 1 FROM candle_conflicts q "
            "WHERE q.symbol=candles.symbol AND q.timeframe=candles.timeframe "
            "AND q.timestamp=candles.timestamp AND q.source=candles.source)"
            if has_conflict_table else ""
        )
        candle_rows = db.execute(
            "SELECT timestamp,open,high,low,close,volume,symbol,timeframe,source FROM candles "
            "WHERE symbol=? AND timeframe=? AND source=?" + conflict_filter + " ORDER BY timestamp",
            (symbol, timeframe, candle_source.lower()),
        ).fetchall()
        quote_rows = db.execute(
            """SELECT m.exchange_ts,m.receive_ts,b.best_bid,b.best_ask,b.bid_size,b.ask_size,
                      m.source,m.sequence_quality,m.market_scope,m.execution_authorized,m.exchange_age_seconds
               FROM futures_l2_snapshot_metadata m
               JOIN order_book_snapshots b
                 ON b.symbol=m.symbol AND b.timestamp=m.exchange_ts AND b.source=m.source
               WHERE m.symbol=? AND m.source=? AND m.market_scope=?
                 AND m.execution_authorized=1 AND m.sequence_quality='SEQUENCE_CONTIGUOUS'
               ORDER BY m.receive_ts""",
            (symbol, quote_source.lower(), FUTURES_SCOPE),
        ).fetchall()
        depth_rows = db.execute(
            """SELECT l.timestamp,l.side,l.level,l.price,l.quantity
               FROM order_book_levels l
               JOIN futures_l2_snapshot_metadata m
                 ON m.symbol=l.symbol AND m.exchange_ts=l.timestamp AND m.source=l.source
               WHERE l.symbol=? AND l.source=? AND m.market_scope=?
                 AND m.execution_authorized=1 AND m.sequence_quality='SEQUENCE_CONTIGUOUS'
               ORDER BY l.timestamp,l.side,l.level""",
            (symbol, quote_source.lower(), FUTURES_SCOPE),
        ).fetchall()
        funding_rows = db.execute(
            "SELECT timestamp,funding_rate,source FROM funding_settlements "
            "WHERE symbol=? AND source=? ORDER BY timestamp",
            (symbol, funding_source.lower()),
        ).fetchall()
        mark_rows = db.execute(
            """SELECT exchange_ts,payload_json,provider,quality_status
               FROM futures_market_observations
               WHERE symbol=? AND provider=? AND market_type='linear_perpetual'
                 AND event_type='mark' AND quality_status='FRESH'
               ORDER BY exchange_ts""",
            (symbol, mark_source.lower()),
        ).fetchall()
    candles = [OHLCV(_iso(r[0]), Decimal(r[1]), Decimal(r[2]), Decimal(r[3]),
                     Decimal(r[4]), Decimal(r[5]), r[6], r[7], r[8]) for r in candle_rows]
    depth_by_stamp: dict[str, dict[str, list[tuple[float, float]]]] = {}
    for stamp, side, level, price, quantity in depth_rows:
        sides = depth_by_stamp.setdefault(stamp, {"bid": [], "ask": []})
        sides[side].append((float(price), float(quantity)))
    quotes = []
    for r in quote_rows:
        stamp = r[0]
        depth = depth_by_stamp.get(stamp, {"bid": [], "ask": []})
        quotes.append(ExecutableQuote(
            _iso(stamp), _iso(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]),
            r[6], r[7], r[8], bool(r[9]), float(r[10]), symbol,
            tuple(depth["bid"]), tuple(depth["ask"]),
        ))
    funding = [RealizedFunding(_iso(r[0]), float(r[1]), r[2], symbol) for r in funding_rows]
    marks = []
    for stamp, payload, provider, quality in mark_rows:
        data = json.loads(payload)
        marks.append(MarkPrice(_iso(stamp), float(data["mark_price"]), provider, quality, symbol))
    if not candles or not quotes:
        raise ValueError("exact-source OHLCV or authorized Futures L2 is missing")
    return {
        "symbol": symbol, "timeframe": timeframe,
        "candle_source": candle_source.lower(), "quote_source": quote_source.lower(),
        "funding_source": funding_source.lower(), "mark_source": mark_source.lower(),
        "candles": candles, "quotes": quotes, "funding": funding, "marks": marks,
        "funding_coverage_verified": False,
        "source_selection_explicit": True,
    }


def _next_quote(quotes, cursor, earliest, deadline, config, *, window_end=None):
    if window_end is not None:
        deadline = min(deadline, window_end)
    while cursor < len(quotes) and (
        quotes[cursor].receive_ts < earliest or quotes[cursor].exchange_ts < earliest
    ):
        cursor += 1
    if cursor >= len(quotes):
        return None, cursor
    q = quotes[cursor]
    if q.receive_ts > deadline or (window_end is not None and q.exchange_ts > window_end):
        return None, cursor
    age = abs((q.receive_ts - q.exchange_ts).total_seconds())
    if age > config.max_quote_age_seconds:
        return None, cursor + 1
    return q, cursor + 1


def _fill_details(q, side, opening, quantity, config):
    """Return depth VWAP and book-walk impact; never extrapolate beyond captured depth."""
    is_buy = (side == "LONG" and opening) or (side == "SHORT" and not opening)
    reference = q.best_ask if is_buy else q.best_bid
    levels = q.ask_levels if is_buy else q.bid_levels
    if config.require_full_depth and not levels:
        return None
    if not levels:
        available = q.ask_size if is_buy else q.bid_size
        if quantity > available * config.max_top_book_participation:
            return None
        slip = config.slippage_bps_per_side / 10000.0
        price = reference * (1 + slip if is_buy else 1 - slip)
        return price, config.slippage_bps_per_side

    remaining = quantity
    filled_notional = 0.0
    filled_quantity = 0.0
    for price, level_quantity in levels:
        executable_quantity = level_quantity * config.max_top_book_participation
        take = min(remaining, executable_quantity)
        if take <= 0:
            continue
        filled_notional += take * price
        filled_quantity += take
        remaining -= take
        if remaining <= max(1e-12, quantity * 1e-10):
            break
    if remaining > max(1e-12, quantity * 1e-10) or filled_quantity <= 0:
        return None
    depth_vwap = filled_notional / filled_quantity
    impact_bps = abs(depth_vwap - reference) / reference * 10000.0
    extra = config.slippage_bps_per_side / 10000.0
    adjusted = depth_vwap * (1 + extra if is_buy else 1 - extra)
    return adjusted, impact_bps


def _fill(q, side, opening, quantity, config):
    result = _fill_details(q, side, opening, quantity, config)
    return result[0] if result is not None else None


def _funding_cost(position, exit_ts, funding, marks, config, funding_source):
    start = position["entry_quote"].exchange_ts
    cost, count = 0.0, 0
    for event in funding:
        if not (start < event.timestamp <= exit_ts):
            continue
        if event.source.lower() != funding_source:
            continue
        candidates = [m for m in marks if m.timestamp <= event.timestamp and m.source.lower() == funding_source]
        if not candidates:
            raise ValueError("FUNDING_MARK_PRICE_MISSING")
        mark = candidates[-1]
        age = (event.timestamp - mark.timestamp).total_seconds()
        if age < 0 or age > config.max_mark_age_seconds:
            raise ValueError("FUNDING_MARK_PRICE_STALE")
        sign = 1.0 if position["side"] == "LONG" else -1.0
        cost += position["quantity"] * mark.price * event.rate * sign
        count += 1
    return cost, count


def _close(position, q, reason, funding, marks, config, funding_source):
    side = position["side"]
    exit_fill = _fill_details(q, side, False, position["quantity"], config)
    if exit_fill is None:
        raise ValueError("DEPTH_EXIT_CAPACITY_INSUFFICIENT" if config.require_full_depth else "TOP_OF_BOOK_EXIT_CAPACITY_INSUFFICIENT")
    exit_price, exit_depth_impact = exit_fill
    gross = ((exit_price - position["entry_price"]) * position["quantity"]
             if side == "LONG" else (position["entry_price"] - exit_price) * position["quantity"])
    exit_fee = exit_price * position["quantity"] * config.fee_bps_per_side / 10000.0
    funding_cost, funding_count = _funding_cost(position, q.exchange_ts, funding, marks, config, funding_source)
    fees = position["entry_fee"] + exit_fee
    net = gross - fees - funding_cost
    entry_q = position["entry_quote"]
    return CostedTrade(
        side, entry_q.exchange_ts.isoformat(), q.exchange_ts.isoformat(),
        entry_q.exchange_ts.isoformat(), q.exchange_ts.isoformat(),
        entry_q.receive_ts.isoformat(), q.receive_ts.isoformat(),
        position["entry_price"], exit_price, position["quantity"], gross, fees,
        funding_cost, net,
        (entry_q.best_ask - entry_q.best_bid) / ((entry_q.best_ask + entry_q.best_bid) / 2) * 10000,
        (q.best_ask - q.best_bid) / ((q.best_ask + q.best_bid) / 2) * 10000,
        config.fee_bps_per_side, config.slippage_bps_per_side, funding_count, reason,
        position.get("entry_depth_impact_bps", 0.0), exit_depth_impact,
    )


def _run_window(rows, quotes, funding, marks, *, start_index, end_index, interval,
                config, parameters, signal_provider, funding_source):
    trades, reasons = [], []
    cursor, position, last_position_quote = 0, None, None
    if start_index >= end_index:
        return {"trades": [], "reasons": ["EMPTY_OOS_WINDOW"], "coverage_gap_seconds": None}
    window_start = rows[start_index].timestamp
    window_end = rows[end_index - 1].timestamp + timedelta(seconds=interval)
    in_window = [q for q in quotes if window_start <= q.exchange_ts <= window_end
                 and window_start <= q.receive_ts <= window_end]
    gaps = [(b.exchange_ts - a.exchange_ts).total_seconds() for a, b in zip(in_window, in_window[1:])]
    max_gap = max(gaps) if gaps else None
    if max_gap is None or max_gap > config.max_quote_gap_seconds:
        reasons.append("QUOTE_COVERAGE_GAP")

    def check_exit(q):
        if position["side"] == "LONG":
            return "STOP_LOSS" if q.best_bid <= position["stop"] else (
                "TAKE_PROFIT" if q.best_bid >= position["target"] else None)
        return "STOP_LOSS" if q.best_ask >= position["stop"] else (
            "TAKE_PROFIT" if q.best_ask <= position["target"] else None)

    def close_position(q, reason):
        nonlocal position, last_position_quote
        trades.append(_close(position, q, reason, funding, marks, config, funding_source))
        position, last_position_quote = None, None

    for i in range(start_index, end_index):
        candle = rows[i]
        decision = candle.timestamp + timedelta(seconds=interval)
        history = rows[max(0, i - 199): i + 1]
        signal = signal_provider(history, parameters=parameters)

        # Only quotes actually received by this decision time can trigger an exit.
        while (position is not None and cursor < len(quotes)
               and quotes[cursor].receive_ts <= decision
               and quotes[cursor].exchange_ts <= decision):
            q = quotes[cursor]
            cursor += 1
            if q.receive_ts <= window_end and q.exchange_ts <= window_end:
                last_position_quote = q
                trigger = check_exit(q)
                if trigger:
                    try:
                        close_position(q, trigger)
                    except ValueError as exc:
                        reasons.append(str(exc))

        earliest = decision + timedelta(seconds=config.decision_latency_seconds)
        deadline = decision + timedelta(seconds=config.decision_latency_seconds + config.max_quote_age_seconds)
        if position is not None and signal.direction is not None:
            opposite = (position["side"] == "LONG" and signal.direction == Direction.SHORT) or (
                position["side"] == "SHORT" and signal.direction == Direction.LONG)
            if opposite:
                q, next_cursor = _next_quote(
                    quotes, cursor, earliest, deadline, config, window_end=window_end)
                if q is not None:
                    try:
                        close_position(q, "OPPOSITE_SIGNAL")
                        cursor = next_cursor
                    except ValueError as exc:
                        reasons.append(str(exc))

        if position is None and signal.direction is not None and earliest <= window_end:
            q, next_cursor = _next_quote(
                quotes, cursor, earliest, deadline, config, window_end=window_end)
            if q is not None:
                side = signal.direction.value
                reference = q.best_ask if side == "LONG" else q.best_bid
                slip_factor = config.slippage_bps_per_side / 10000.0
                estimated_fill = reference * (1 + slip_factor if side == "LONG" else 1 - slip_factor)
                qty = config.fixed_quote_notional / estimated_fill
                entry_fill = _fill_details(q, side, True, qty, config)
                if entry_fill is None:
                    reasons.append("DEPTH_ENTRY_CAPACITY_INSUFFICIENT" if config.require_full_depth else "TOP_OF_BOOK_ENTRY_CAPACITY_INSUFFICIENT")
                    cursor = next_cursor
                    continue
                entry_price, entry_depth_impact = entry_fill
                qty = config.fixed_quote_notional / entry_price
                entry_fee = entry_price * qty * config.fee_bps_per_side / 10000.0
                stop_distance = abs(float(signal.entry_price) - float(signal.stop_loss)) if signal.stop_loss else 0.0
                target_distance = abs(float(signal.take_profit) - float(signal.entry_price)) if signal.take_profit else 0.0
                if stop_distance <= 0 or target_distance <= 0:
                    reasons.append("SIGNAL_BRACKET_MISSING")
                    cursor = next_cursor
                    continue
                position = {
                    "side": side, "entry_price": entry_price, "quantity": qty,
                    "entry_fee": entry_fee, "entry_quote": q,
                    "stop": entry_price - stop_distance if side == "LONG" else entry_price + stop_distance,
                    "target": entry_price + target_distance if side == "LONG" else entry_price - target_distance,
                    "entry_depth_impact_bps": entry_depth_impact,
                }
                last_position_quote = q
                cursor = next_cursor

    # Drain only observations received inside this OOS interval. Never use a
    # quote from the next test window to close this window's position.
    while position is not None and cursor < len(quotes) and quotes[cursor].receive_ts <= window_end:
        q = quotes[cursor]
        cursor += 1
        if q.exchange_ts > window_end:
            continue
        last_position_quote = q
        trigger = check_exit(q)
        if trigger:
            try:
                close_position(q, trigger)
            except ValueError as exc:
                reasons.append(str(exc))
    if position is not None:
        quote_age = (
            abs((window_end - last_position_quote.exchange_ts).total_seconds())
            if last_position_quote is not None else math.inf
        )
        if (last_position_quote is None
                or last_position_quote.receive_ts <= position["entry_quote"].receive_ts
                or quote_age > config.max_quote_age_seconds):
            reasons.append("UNRESOLVED_POSITION_AT_WINDOW_END")
        else:
            try:
                close_position(last_position_quote, "OOS_WINDOW_END")
            except ValueError as exc:
                reasons.append(str(exc))
    return {"trades": trades, "reasons": sorted(set(reasons)),
            "coverage_gap_seconds": round(max_gap, 3) if max_gap is not None else None}


def run_costed_walk_forward(
    candles: Iterable[OHLCV], quotes: Iterable[ExecutableQuote],
    funding: Iterable[RealizedFunding], marks: Iterable[MarkPrice], *,
    candle_source: str, quote_source: str, funding_source: str, mark_source: str,
    config: CostedReplayConfig | None = None,
    funding_coverage_verified: bool = False,
    signal_provider: Callable = generate_signal,
) -> dict:
    """Run fixed-rule, non-overlapping OOS windows with executable quote-side fills."""
    cfg = config or CostedReplayConfig()
    cfg.validate()
    rows, qs, fs, ms, interval, symbol, timeframe = _validate_inputs(
        list(candles), list(quotes), list(funding), list(marks),
        candle_source=candle_source.lower(), quote_source=quote_source.lower(),
        funding_source=funding_source.lower(), mark_source=mark_source.lower(), config=cfg)
    if not qs:
        raise ValueError("no valid authorized executable quotes")
    if candle_source.lower() != funding_source.lower() or candle_source.lower() != mark_source.lower():
        raise ValueError("venue identity mismatch across candles, funding and mark prices")
    if quote_source.lower() != candle_source.lower() and not quote_source.lower().startswith(candle_source.lower() + "_"):
        raise ValueError("venue identity mismatch between candles and Futures L2 quotes")
    first_quote = qs[0].exchange_ts
    first_oos = next((i for i, c in enumerate(rows)
                      if c.timestamp + timedelta(seconds=interval) >= first_quote), None)
    if first_oos is None:
        raise ValueError("no candles overlap executable quote history")
    first_oos = max(first_oos, cfg.train_bars)
    windows = []
    start = first_oos
    risk = RiskParameters(fixed_quote_notional=cfg.fixed_quote_notional, fee_rate=0.0, slippage_rate=0.0)
    while start + cfg.test_bars <= len(rows):
        end = start + cfg.test_bars
        report = _run_window(
            rows, qs, fs, ms, start_index=start, end_index=end, interval=interval,
            config=cfg, parameters=risk, signal_provider=signal_provider,
            funding_source=funding_source.lower())
        trade_dicts = [asdict(t) for t in report["trades"]]
        net = sum(t.net_pnl for t in report["trades"])
        gross = sum(t.gross_pnl for t in report["trades"])
        fees = sum(t.fees for t in report["trades"])
        fund_cost = sum(t.funding for t in report["trades"])
        wins = sum(t.net_pnl > 0 for t in report["trades"])
        gains = sum(t.net_pnl for t in report["trades"] if t.net_pnl > 0)
        losses = abs(sum(t.net_pnl for t in report["trades"] if t.net_pnl < 0))
        data_fp = _fingerprint({
            "symbol": symbol, "timeframe": timeframe,
            "candles": [(c.timestamp.isoformat(), str(c.open), str(c.high), str(c.low), str(c.close), str(c.volume)) for c in rows[start:end]],
            "quotes": [(q.exchange_ts.isoformat(), q.receive_ts.isoformat(), q.best_bid, q.best_ask, q.bid_size, q.ask_size, q.bid_levels, q.ask_levels) for q in qs if rows[start].timestamp <= q.exchange_ts <= rows[end-1].timestamp + timedelta(seconds=interval)],
            "funding": [(f.timestamp.isoformat(), f.rate, f.source) for f in fs],
            "marks": [(m.timestamp.isoformat(), m.price, m.source) for m in ms],
            "config": asdict(cfg), "sources": [candle_source, quote_source, funding_source, mark_source],
        })
        windows.append({
            "window_id": _fingerprint({"symbol": symbol, "start": rows[start].timestamp.isoformat(),
                                       "end": rows[end-1].timestamp.isoformat(), "data": data_fp}),
            "train_start": rows[max(0, start-cfg.train_bars)].timestamp.isoformat(),
            "train_end": rows[start-1].timestamp.isoformat(),
            "test_start": rows[start].timestamp.isoformat(),
            "test_end": rows[end-1].timestamp.isoformat(),
            "evaluation_id": _fingerprint({"window": data_fp, "config": asdict(cfg)}),
            "dataset_fingerprint": data_fp,
            "trade_count": len(trade_dicts),
            "partial_closed_trade_gross_pnl": gross,
            "partial_closed_trade_fees": fees,
            "partial_closed_trade_funding": fund_cost,
            "partial_closed_trade_net_pnl": net,
            "gross_pnl": None if report["reasons"] else gross,
            "fees": None if report["reasons"] else fees,
            "funding": None if report["reasons"] else fund_cost,
            "net_pnl": None if report["reasons"] else net,
            "win_rate": (wins / len(trade_dicts) if trade_dicts else 0.0) if not report["reasons"] else None,
            "profit_factor": (gains / losses if losses else (None if gains else 0.0)) if not report["reasons"] else None,
            "profit_factor_unbounded": bool(gains and not losses) if not report["reasons"] else False,
            "expectancy_net": (net / len(trade_dicts) if trade_dicts else 0.0) if not report["reasons"] else None,
            "coverage_gap_seconds": report["coverage_gap_seconds"],
            "trades": trade_dicts, "reasons": report["reasons"],
        })
        start += cfg.step_bars
    all_trades = [trade for window in windows for trade in window["trades"]]
    all_net = sum(t["net_pnl"] for t in all_trades)
    all_gains = sum(t["net_pnl"] for t in all_trades if t["net_pnl"] > 0)
    all_losses = abs(sum(t["net_pnl"] for t in all_trades if t["net_pnl"] < 0))
    reasons = []
    if len(windows) < 30:
        reasons.append("INSUFFICIENT_INDEPENDENT_OOS_WINDOWS")
    if not cfg.fee_verified:
        reasons.append("FEE_TIER_NOT_VERIFIED")
    if not cfg.slippage_calibrated:
        reasons.append("SLIPPAGE_MODEL_NOT_CALIBRATED")
    if not funding_coverage_verified:
        reasons.append("FUNDING_COVERAGE_NOT_VERIFIED")
    for window in windows:
        reasons.extend(window["reasons"])
    if any(w["reasons"] for w in windows):
        reasons.append("ONE_OR_MORE_OOS_WINDOWS_INVALID")
    if any(w["trade_count"] == 0 for w in windows):
        reasons.append("OOS_WINDOWS_WITHOUT_TRADES")
    result_fp = _fingerprint({
        "symbol": symbol, "timeframe": timeframe, "sources": [candle_source, quote_source, funding_source, mark_source],
        "windows": [(w["evaluation_id"], w["dataset_fingerprint"]) for w in windows],
        "config": asdict(cfg),
    })
    blocked = bool(reasons)
    return {
        "schema_version": "atlas-costed-walk-forward-v1",
        "status": "BLOCKED" if blocked else "RESEARCH_ONLY_COMPLETE",
        "symbol": symbol, "timeframe": timeframe,
        "source_identity": {"candles": candle_source, "quotes": quote_source,
                            "funding": funding_source, "mark": mark_source},
        "cost_model": {
            "fee_bps_per_side": cfg.fee_bps_per_side, "fee_verified": cfg.fee_verified,
            "slippage_bps_per_side": cfg.slippage_bps_per_side,
            "slippage_calibrated": cfg.slippage_calibrated,
            "depth_aware_vwap": cfg.require_full_depth,
            "max_depth_level_participation": cfg.max_top_book_participation,
            "top_book_participation_cap": cfg.max_top_book_participation,
            "decision_latency_seconds": cfg.decision_latency_seconds,
        },
        "funding_coverage_verified": funding_coverage_verified,
        "window_count": len(windows), "trade_count": len(all_trades),
        "partial_closed_trade_totals": {
            "gross_pnl": sum(t["gross_pnl"] for t in all_trades),
            "fees": sum(t["fees"] for t in all_trades),
            "funding": sum(t["funding"] for t in all_trades),
            "net_pnl": all_net,
            "profit_factor": all_gains / all_losses if all_losses else (None if all_gains else 0.0),
        },
        "gross_pnl": None if blocked else sum(t["gross_pnl"] for t in all_trades),
        "fees": None if blocked else sum(t["fees"] for t in all_trades),
        "funding": None if blocked else sum(t["funding"] for t in all_trades),
        "net_pnl": None if blocked else all_net,
        "profit_factor": None if blocked else (all_gains / all_losses if all_losses else (None if all_gains else 0.0)),
        "profit_factor_unbounded": bool(all_gains and not all_losses) if not blocked else False,
        "expectancy_net": None if blocked else (all_net / len(all_trades) if all_trades else 0.0),
        "windows": windows, "result_fingerprint": result_fp, "reasons": sorted(set(reasons)),
        "eligible_for_paper_edge_gate": False,
        "execution_authorized": False, "dispatch_enabled": False, "live_trading_enabled": False,
        "read_only": True,
        "limitations": [
            "This is a fixed-parameter rolling OOS replay; no parameter fitting is performed in the training window.",
            "Fees and extra slippage are explicit model assumptions unless independently verified/calibrated.",
            "Funding is charged only at observed settlement timestamps using the latest prior same-venue Mark Price.",
            "Funding coverage completeness must be independently attested; absent settlements are not assumed to prove zero funding.",
            "Depth-aware VWAP walks only captured authorized L2 levels with a per-level participation cap; deeper unobserved liquidity is never extrapolated.",
            "An additional explicit slippage assumption remains on top of observed depth impact until calibrated from actual execution records.",
            "At least 30 non-overlapping OOS windows and all cost provenance gates are required before Edge Gate consideration.",
        ],
    }
