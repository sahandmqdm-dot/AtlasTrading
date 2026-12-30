"""Tests for atlas.analysis.margin_indicators (pure Decimal indicators)."""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from atlas.analysis import margin_indicators as mi
from atlas.analysis.margin_indicators import Bar


def bar(ts, o, h, l, c, v=1):
    return Bar(ts, D(o), D(h), D(l), D(c), D(v))


def test_ema_known_values_and_padding():
    out = mi.ema([D(x) for x in (1, 2, 3, 4, 5)], 3)
    assert out[:2] == [None, None]
    assert out[2:] == [D(2), D(3), D(4)]


def test_ema_insufficient_history_is_all_none():
    assert mi.ema([D(1), D(2)], 5) == [None, None]


def test_ema_constant_series_is_constant():
    assert set(mi.ema([D(10)] * 30, 5)[4:]) == {D(10)}


def test_rsi_extremes_and_flat():
    up = mi.rsi([D(i) for i in range(1, 31)])
    down = mi.rsi([D(i) for i in range(30, 0, -1)])
    flat = mi.rsi([D(5)] * 30)
    assert up[-1] == D(100) and down[-1] == D(0) and flat[-1] == D(50)
    assert up[:14] == [None] * 14


def test_atr_constant_range():
    bars = [bar(i * 900, 10, 12, 10, 11) for i in range(30)]
    out = mi.atr(bars, 14)
    assert out[13] is None and out[14] == D(2) and out[-1] == D(2)


def test_atr_needs_n_plus_one_bars():
    assert mi.atr([bar(0, 1, 2, 1, 2)] * 14, 14) == [None] * 14


def test_macd_alignment_and_zero_on_constant():
    line, sig, hist = mi.macd([D(7)] * 60)
    assert len(line) == len(sig) == len(hist) == 60
    assert line[24] is None and line[25] == D(0)
    assert hist[-1] == D(0)
    assert sig[25 + 7] is None and sig[25 + 8] == D(0)


def test_vwap_and_zero_volume_guard():
    bars = [bar(0, 10, 10, 10, 10, 1), bar(900, 20, 20, 20, 20, 3)]
    assert mi.vwap(bars, 2) == D("17.5")
    assert mi.vwap(bars, 3) is None
    assert mi.vwap([bar(0, 1, 1, 1, 1, 0)], 1) is None


def test_swings_and_structure():
    highs = [1, 3, 2, 5, 4, 6, 5]
    lows = [0, 2, 1, 4, 3, 5, 4]
    bars = [bar(i * 900, h, h, l, h) for i, (h, l) in enumerate(zip(highs, lows))]
    piv = mi.swings(bars, 1)
    assert [(s.index, s.kind) for s in piv] == [(1, "H"), (2, "L"), (3, "H"), (4, "L"), (5, "H")]
    assert mi.structure(piv) == "UP"


def test_swings_are_confirmed_only_no_lookahead():
    bars = [bar(i * 900, h, h, h - 1, h) for i, h in enumerate([1, 2, 3, 9])]
    assert mi.swings(bars, 1) == []            # last bar's pivot needs a later bar to confirm


def test_structure_down_and_unknown():
    s = [mi.Swing(0, D(5), "H"), mi.Swing(1, D(3), "L"), mi.Swing(2, D(4), "H"), mi.Swing(3, D(2), "L")]
    assert mi.structure(s) == "DOWN"
    assert mi.structure(s[:2]) is None
    mixed = [mi.Swing(0, D(5), "H"), mi.Swing(1, D(2), "L"), mi.Swing(2, D(6), "H"), mi.Swing(3, D(1), "L")]
    assert mi.structure(mixed) == "MIXED"


def test_contiguous_tail_drops_everything_before_a_gap():
    bars = [bar(t, 1, 1, 1, 1) for t in (0, 60, 120, 300, 360)]
    assert [b.ts for b in mi.contiguous_tail(bars, 60)] == [300, 360]
    assert mi.contiguous_tail([], 60) == []


def test_resample_only_complete_aligned_groups():
    bars = [bar(i * 900, 1 + i, 2 + i, i, 1 + i, 1) for i in range(8)]
    hourly = mi.resample(bars, 900, 3600)
    assert [b.ts for b in hourly] == [0, 3600]
    first = hourly[0]
    assert (first.o, first.h, first.l, first.c, first.v) == (D(1), D(5), D(0), D(4), D(4))
    assert [b.ts for b in mi.resample(bars[:7], 900, 3600)] == [0]       # incomplete trailing hour dropped
    assert [b.ts for b in mi.resample(bars[1:], 900, 3600)] == [3600]    # incomplete leading hour dropped
    with pytest.raises(ValueError):
        mi.resample(bars, 900, 1000)


def test_resample_requires_contiguity_inside_group():
    bars = [bar(0, 1, 1, 1, 1), bar(900, 1, 1, 1, 1), bar(2700, 1, 1, 1, 1), bar(3600 - 900 * 0, 1, 1, 1, 1)]
    assert mi.resample(bars, 900, 3600) == []


def test_efficiency_ratio():
    assert mi.efficiency_ratio([D(i) for i in range(25)], 20) == D(1)
    zig = [D(x) for x in [1, 2] * 15]
    assert mi.efficiency_ratio(zig, 20) < D("0.1")
    assert mi.efficiency_ratio([D(1)] * 5, 20) is None


def test_up_down_volume_ratio():
    up = [bar(i, 1, 2, 1, 2, 3) for i in range(10)]
    down = [bar(i, 2, 2, 1, 1, 1) for i in range(10, 20)]
    assert mi.up_down_volume_ratio(up + down, 20) == D(3)
    assert mi.up_down_volume_ratio(up, 20) is None


def test_percentile_rank():
    assert mi.percentile_rank([D(1), D(2), D(3), D(4)], D(3)) == D("0.75")
    assert mi.percentile_rank([], D(1)) is None
