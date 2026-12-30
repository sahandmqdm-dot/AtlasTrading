"""Pure Decimal indicators for the paper-only Margin scenario engine.

No I/O. Every function returns None (or a None-padded list) when the input is
too short: insufficient history is never filled in or approximated.
Pivots are confirmed only after `k` later bars exist, so nothing here can
look ahead of the last completed bar.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

_ZERO = Decimal(0)
_ONE = Decimal(1)
_TWO = Decimal(2)
_HUNDRED = Decimal(100)


@dataclass(frozen=True)
class Bar:
    """A completed candle. ts is the open time in epoch seconds; prices in IRR."""
    ts: int
    o: Decimal
    h: Decimal
    l: Decimal
    c: Decimal
    v: Decimal


def ema(values: Sequence[Decimal], n: int) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(values)
    if n < 1 or len(values) < n:
        return out
    k = _TWO / (n + 1)
    prev = sum(values[:n], _ZERO) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = values[i] * k + prev * (_ONE - k)
        out[i] = prev
    return out


def rsi(closes: Sequence[Decimal], n: int = 14) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(closes)
    if len(closes) < n + 1:
        return out
    gains = [max(closes[i] - closes[i - 1], _ZERO) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], _ZERO) for i in range(1, len(closes))]
    avg_g, avg_l = sum(gains[:n], _ZERO) / n, sum(losses[:n], _ZERO) / n

    def value(g: Decimal, l: Decimal) -> Decimal:
        if l == 0:
            return Decimal(50) if g == 0 else _HUNDRED
        return _HUNDRED - _HUNDRED / (_ONE + g / l)

    out[n] = value(avg_g, avg_l)
    for i in range(n, len(gains)):
        avg_g = (avg_g * (n - 1) + gains[i]) / n
        avg_l = (avg_l * (n - 1) + losses[i]) / n
        out[i + 1] = value(avg_g, avg_l)
    return out


def atr(bars: Sequence[Bar], n: int = 14) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(bars)
    if len(bars) < n + 1:
        return out
    tr = [max(b.h - b.l, abs(b.h - p.c), abs(b.l - p.c)) for p, b in zip(bars, bars[1:])]
    prev = sum(tr[:n], _ZERO) / n
    out[n] = prev
    for i in range(n, len(tr)):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i + 1] = prev
    return out


def macd(closes: Sequence[Decimal], fast: int = 12, slow: int = 26, signal: int = 9
         ) -> tuple[list[Decimal | None], list[Decimal | None], list[Decimal | None]]:
    ef, es = ema(closes, fast), ema(closes, slow)
    line: list[Decimal | None] = [a - b if a is not None and b is not None else None for a, b in zip(ef, es)]
    first = next((i for i, v in enumerate(line) if v is not None), None)
    sig: list[Decimal | None] = [None] * len(closes)
    if first is not None:
        tail = [v for v in line[first:] if v is not None]
        for offset, v in enumerate(ema(tail, signal)):
            sig[first + offset] = v
    hist: list[Decimal | None] = [m - s if m is not None and s is not None else None for m, s in zip(line, sig)]
    return line, sig, hist


def vwap(bars: Sequence[Bar], window: int) -> Decimal | None:
    sample = bars[-window:] if window > 0 else []
    volume = sum((b.v for b in sample), _ZERO)
    if len(sample) < window or volume <= 0:
        return None
    return sum(((b.h + b.l + b.c) / 3 * b.v for b in sample), _ZERO) / volume


def efficiency_ratio(closes: Sequence[Decimal], n: int = 20) -> Decimal | None:
    if len(closes) < n + 1:
        return None
    window = closes[-(n + 1):]
    path = sum((abs(b - a) for a, b in zip(window, window[1:])), _ZERO)
    return _ZERO if path == 0 else abs(window[-1] - window[0]) / path


def up_down_volume_ratio(bars: Sequence[Bar], n: int = 20) -> Decimal | None:
    sample = bars[-n:]
    if len(sample) < n:
        return None
    up = sum((b.v for b in sample if b.c > b.o), _ZERO)
    down = sum((b.v for b in sample if b.c < b.o), _ZERO)
    if up == 0 and down == 0:
        return None
    return Decimal("Infinity") if down == 0 else up / down


def percentile_rank(history: Sequence[Decimal], x: Decimal) -> Decimal | None:
    if not history:
        return None
    return Decimal(sum(1 for v in history if v <= x)) / len(history)


@dataclass(frozen=True)
class Swing:
    index: int
    price: Decimal
    kind: str   # "H" or "L"


def swings(bars: Sequence[Bar], k: int = 2) -> list[Swing]:
    """Confirmed pivots only: a pivot needs k strictly lower/higher bars on both sides."""
    out: list[Swing] = []
    for i in range(k, len(bars) - k):
        window = [bars[j] for j in range(i - k, i + k + 1) if j != i]
        if all(bars[i].h > b.h for b in window):
            out.append(Swing(i, bars[i].h, "H"))
        elif all(bars[i].l < b.l for b in window):
            out.append(Swing(i, bars[i].l, "L"))
    return out


def structure(pivots: Sequence[Swing]) -> str | None:
    """UP (HH+HL), DOWN (LH+LL), MIXED; None if fewer than two highs or two lows."""
    highs = [s.price for s in pivots if s.kind == "H"][-2:]
    lows = [s.price for s in pivots if s.kind == "L"][-2:]
    if len(highs) < 2 or len(lows) < 2:
        return None
    hh, hl = highs[1] > highs[0], lows[1] > lows[0]
    lh, ll = highs[1] < highs[0], lows[1] < lows[0]
    if hh and hl:
        return "UP"
    if lh and ll:
        return "DOWN"
    return "MIXED"


def contiguous_tail(bars: Sequence[Bar], res_s: int) -> list[Bar]:
    """Longest trailing run with no missing intervals (gaps make indicators invalid)."""
    if not bars:
        return []
    start = len(bars) - 1
    while start > 0 and bars[start].ts - bars[start - 1].ts == res_s:
        start -= 1
    return list(bars[start:])


def resample(bars: Sequence[Bar], res_s: int, target_s: int) -> list[Bar]:
    """Aggregate to a higher timeframe; only fully populated, epoch-aligned groups survive."""
    if target_s % res_s != 0 or target_s <= res_s:
        raise ValueError("target must be a larger whole multiple of the source resolution")
    need = target_s // res_s
    groups: dict[int, list[Bar]] = {}
    for b in bars:
        groups.setdefault(b.ts - b.ts % target_s, []).append(b)
    out: list[Bar] = []
    for start in sorted(groups):
        g = groups[start]
        if len(g) == need and [b.ts for b in g] == [start + i * res_s for i in range(need)]:
            out.append(Bar(start, g[0].o, max(b.h for b in g), min(b.l for b in g), g[-1].c,
                           sum((b.v for b in g), _ZERO)))
    return out


def last(values: Sequence[Decimal | None]) -> Decimal | None:
    return values[-1] if values else None
