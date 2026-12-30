"""Tests for the paper-only Signal Lifecycle (atlas.analysis.margin_lifecycle).

Synthetic, deterministic candles (IRR, Decimal). No DB, no network, no orders: any sqlite3.connect
during these tests fails the test.
"""
from __future__ import annotations

import dataclasses
import inspect
import sqlite3
from dataclasses import replace
from decimal import Decimal as D

import pytest

from atlas.analysis import margin_lifecycle as ml
from atlas.analysis.margin_indicators import Bar
from atlas.analysis.margin_lifecycle import (
    ACTIVE, ALLOWED_TRANSITIONS, CREATED, EXPIRED, INVALIDATED, STATES, STOPPED_OUT, TERMINAL_STATES,
    TP1_HIT, TP2_HIT, TP3_HIT, WAITING_FOR_ENTRY, IllegalTransition, LifecycleConfig, LifecycleError,
    Observation, advance, arm, can_transition, create_signal, transition,
)
from atlas.analysis.margin_scenario import ExternalConfirmation, MarginScenario, build_scenario

T0 = 14400 * 125000 + 900 * 200          # analysis bar close; first usable candle opens here
ENTRY_DEADLINE = T0 + 8 * 900
EXPIRES = T0 + 96 * 900
RES = 900


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("lifecycle tests must not open any database")
    monkeypatch.setattr(sqlite3, "connect", boom)


# ------------------------------------------------------------------ builders ---
def scenario(side="LONG", **over) -> MarginScenario:
    if side == "LONG":
        entry, stop, tps = D("1000000"), D("990000"), [D("1015000"), D("1025000"), D("1040000")]
    else:
        entry, stop, tps = D("1000000"), D("1010000"), [D("985000"), D("975000"), D("960000")]
    sc = MarginScenario(symbol="BTCIRT", analysis_ts=T0 + 60, direction=side, signal_id=f"sig-{side.lower()}",
                        analysis_bar_close_ts=T0, entry=entry, stop_loss=stop, take_profits=tps,
                        entry_order_type="MARKET", expires_at=EXPIRES)
    for k, v in over.items():
        setattr(sc, k, v)
    return sc


def armed(side="LONG", **cfg) -> ml.SignalLifecycle:
    return arm(create_signal(scenario(side), config=LifecycleConfig(**cfg) if cfg else None), T0 + 60)


def bar(i, lo, hi, close=None) -> Bar:
    lo, hi = D(lo), D(hi)
    mid = (lo + hi) // 2
    c = D(close) if close is not None else mid
    return Bar(T0 + RES * i, mid, hi, lo, c, D(100))


def obs(i, lo, hi, close=None, *, lag=30, **kw) -> Observation:
    return Observation(now_s=T0 + RES * (i + 1) + lag, bar=bar(i, lo, hi, close), **kw)


def tick(now_s, **kw) -> Observation:
    return Observation(now_s=now_s, **kw)


# Long levels: entry 1,000,000  stop 990,000  TP 1,015,000 / 1,025,000 / 1,040,000
ENTRY_TOUCH = (999_000, 1_004_000)
NO_EVENT_WAITING = (1_001_000, 1_003_000)
TP1_RANGE, TP2_RANGE, TP3_RANGE = (1_003_000, 1_016_000), (1_010_000, 1_026_000), (1_020_000, 1_041_000)


def run(sig, *observations, config=None):
    results = []
    for o in observations:
        res = advance(sig, o, config=config)
        sig = res.signal
        results.append(res)
    return sig, results


def to_active(side="LONG"):
    sig = armed(side)
    lo, hi = ENTRY_TOUCH if side == "LONG" else (996_000, 1_001_000)
    return advance(sig, obs(0, lo, hi)).signal


# ---------------------------------------------------------------- creation ---
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_create_signal_records_times_levels_and_paper_flags(side):
    sig = create_signal(scenario(side))
    assert sig.state == CREATED and sig.side == side
    assert (sig.created_at, sig.signal_bar_close_ts) == (T0 + 60, T0)
    assert sig.entry_deadline_at == ENTRY_DEADLINE and sig.expires_at == EXPIRES
    assert sig.activated_at is None and sig.closed_at is None and sig.close_reason is None
    assert sig.risk_distance == D("10000")
    assert sig.target_r() == (D("1.5"), D("2.5"), D("4"))
    assert all(isinstance(x, D) for x in (sig.entry, sig.stop_loss, *sig.take_profits, sig.risk_distance))
    assert (sig.mode, sig.dry_run, sig.live_trading_enabled) == ("PAPER_ONLY", True, False)
    assert sig.execution_authorized is False
    assert (sig.exchange, sig.market_type, sig.price_source) == ("Nobitex", "MARGIN", "NOBITEX_NATIVE")


def test_entry_deadline_is_capped_by_expiry():
    sc = scenario(expires_at=T0 + 3 * 900)
    assert create_signal(sc).entry_deadline_at == T0 + 3 * 900


@pytest.mark.parametrize("direction", ["WAIT", "NO_TRADE", "INSUFFICIENT_DATA"])
def test_non_directional_scenarios_have_no_lifecycle(direction):
    with pytest.raises(LifecycleError, match="LONG/SHORT"):
        create_signal(scenario(direction=direction))


@pytest.mark.parametrize("over, match", [
    ({"entry": 1_000_000.0}, "Decimal"),
    ({"stop_loss": 990000}, "Decimal"),
    ({"stop_loss": D("1000000")}, "ordered"),
    ({"stop_loss": D("1010000")}, "ordered"),
    ({"take_profits": [D("1025000"), D("1015000"), D("1040000")]}, "ordered"),
    ({"take_profits": [D("1015000"), D("1025000")]}, "three"),
    ({"take_profits": [D("1015000"), D("1025000"), D("NaN")]}, "Decimal"),
    ({"signal_id": None}, "signal_id"),
    ({"expires_at": None}, "signal_id"),
    ({"expires_at": T0}, "expires_at"),
    ({"analysis_bar_close_ts": None}, "signal_id"),
    ({"live_trading_enabled": True}, "PAPER_ONLY"),
    ({"dry_run": False}, "PAPER_ONLY"),
    ({"mode": "LIVE"}, "PAPER_ONLY"),
    ({"exchange": "Binance"}, "Nobitex"),
    ({"market_type": "SPOT"}, "Nobitex"),
])
def test_invalid_scenarios_are_refused_not_repaired(over, match):
    with pytest.raises(LifecycleError, match=match):
        create_signal(scenario(**over))


def test_short_levels_must_be_mirrored():
    with pytest.raises(LifecycleError, match="ordered"):
        create_signal(scenario("SHORT", stop_loss=D("990000")))


# -------------------------------------------------------- transition table ---
def _sig_in(state):
    return replace(armed(), state=state)


@pytest.mark.parametrize("src", STATES)
@pytest.mark.parametrize("dst", STATES)
def test_transition_matrix_allowed_and_forbidden(src, dst):
    sig = _sig_in(src)
    expected = dst in ALLOWED_TRANSITIONS[src]
    assert can_transition(src, dst) is expected
    if expected:
        out = transition(sig, dst, at=T0 + 100, reason="TEST", event_id="e1")
        assert out.state == dst and out.transitions[-1].from_state == src
        assert (out.closed_at is not None) == (dst in TERMINAL_STATES)
        assert (out.close_reason == "TEST") == (dst in TERMINAL_STATES)
        assert sig.state == src                                   # input unchanged
    else:
        with pytest.raises(IllegalTransition):
            transition(sig, dst, at=T0 + 100, reason="TEST", event_id="e1")


def test_table_shape_is_exactly_the_specified_flow():
    assert STATES == (CREATED, WAITING_FOR_ENTRY, ACTIVE, TP1_HIT, TP2_HIT, TP3_HIT, STOPPED_OUT, INVALIDATED, EXPIRED)
    assert all(ALLOWED_TRANSITIONS[s] == frozenset() for s in TERMINAL_STATES)
    assert TERMINAL_STATES == {TP3_HIT, STOPPED_OUT, INVALIDATED, EXPIRED}
    assert ALLOWED_TRANSITIONS[CREATED] == {WAITING_FOR_ENTRY, INVALIDATED, EXPIRED}
    assert ALLOWED_TRANSITIONS[ACTIVE] == {TP1_HIT, STOPPED_OUT, INVALIDATED, EXPIRED}


@pytest.mark.parametrize("jump", [(CREATED, ACTIVE), (WAITING_FOR_ENTRY, TP1_HIT), (ACTIVE, TP2_HIT),
                                   (ACTIVE, TP3_HIT), (TP1_HIT, TP3_HIT), (WAITING_FOR_ENTRY, STOPPED_OUT)])
def test_state_jumps_are_illegal(jump):
    with pytest.raises(IllegalTransition):
        transition(_sig_in(jump[0]), jump[1], at=T0, reason="JUMP", event_id="x")


def test_unknown_state_and_bad_arguments_are_rejected():
    with pytest.raises(IllegalTransition):
        transition(armed(), "FILLED", at=T0, reason="R", event_id="x")
    with pytest.raises(LifecycleError):
        transition(armed(), ACTIVE, at=T0, reason="", event_id="x")
    with pytest.raises(LifecycleError):
        transition(armed(), ACTIVE, at=True, reason="R", event_id="x")
    with pytest.raises(LifecycleError, match="Decimal"):
        transition(armed(), ACTIVE, at=T0, reason="R", event_id="x", price=1_000_000.0)


def test_arm_is_once_only():
    sig = create_signal(scenario())
    armed_sig = arm(sig, T0 + 60)
    assert armed_sig.state == WAITING_FOR_ENTRY and armed_sig.transitions[0].reason == "ARMED"
    with pytest.raises(IllegalTransition):
        arm(armed_sig, T0 + 61)
    with pytest.raises(IllegalTransition):
        arm(to_active(), T0 + 2000)


# ------------------------------------------------------------ happy paths ---
def test_long_full_path_one_step_at_a_time_records_every_time_and_reason():
    sig = armed()
    sig, (r0, r1, r2, r3) = run(sig, obs(0, *ENTRY_TOUCH), obs(1, *TP1_RANGE), obs(2, *TP2_RANGE), obs(3, *TP3_RANGE))
    assert [r.transitions[0].to_state for r in (r0, r1, r2, r3)] == [ACTIVE, TP1_HIT, TP2_HIT, TP3_HIT]
    assert [t.to_state for t in sig.transitions] == [WAITING_FOR_ENTRY, ACTIVE, TP1_HIT, TP2_HIT, TP3_HIT]
    assert sig.activated_at == T0 + RES                      # close of the entry candle
    assert sig.closed_at == T0 + 4 * RES and sig.close_reason == "ALL_TARGETS_HIT"
    assert [t.price for t in sig.transitions[1:]] == [D("1000000"), D("1015000"), D("1025000"), D("1040000")]
    assert [t.r_multiple for t in sig.transitions[1:]] == [D("0"), D("1.5"), D("2.5"), D("4")]
    assert sig.targets_hit == 3 and sig.is_terminal
    assert sig.created_at == T0 + 60 and sig.expires_at == EXPIRES


def test_short_full_path_mirrors_long():
    sig = armed("SHORT")
    sig, _ = run(sig, obs(0, 996_000, 1_001_000), obs(1, 984_000, 997_000), obs(2, 974_000, 990_000),
                 obs(3, 959_000, 980_000))
    assert [t.to_state for t in sig.transitions][1:] == [ACTIVE, TP1_HIT, TP2_HIT, TP3_HIT]
    assert [t.r_multiple for t in sig.transitions[1:]] == [D("0"), D("1.5"), D("2.5"), D("4")]
    assert sig.close_reason == "ALL_TARGETS_HIT"


def test_one_candle_can_walk_through_targets_only_via_legal_steps():
    sig = to_active()
    res = advance(sig, obs(1, 1_001_000, 1_045_000))
    assert [(t.from_state, t.to_state) for t in res.transitions] == [
        (ACTIVE, TP1_HIT), (TP1_HIT, TP2_HIT), (TP2_HIT, TP3_HIT)]
    assert len({t.event_id for t in res.transitions}) == 1
    assert all(can_transition(t.from_state, t.to_state) for t in res.transitions)


@pytest.mark.parametrize("side, rng", [("LONG", (985_000, 1_003_000)), ("SHORT", (997_000, 1_015_000))])
def test_stop_out_is_exactly_minus_one_r(side, rng):
    res = advance(to_active(side), obs(1, *rng))
    sig = res.signal
    assert sig.state == STOPPED_OUT and sig.close_reason == "STOP_HIT"
    assert sig.transitions[-1].price == sig.stop_loss
    assert sig.transitions[-1].r_multiple == D("-1")
    assert sig.closed_at == T0 + 2 * RES


def test_stop_after_tp1_keeps_target_history():
    sig, _ = run(to_active(), obs(1, *TP1_RANGE), obs(2, 985_000, 1_005_000))
    assert sig.state == STOPPED_OUT and sig.targets_hit == 1
    assert [t.to_state for t in sig.transitions][-2:] == [TP1_HIT, STOPPED_OUT]


def test_stop_wins_when_stop_and_target_share_a_candle():
    res = advance(to_active(), obs(1, 985_000, 1_020_000))
    assert [t.to_state for t in res.transitions] == [STOPPED_OUT]
    assert res.signal.targets_hit == 0


def test_entry_candle_credits_only_the_stop_never_targets():
    only_tp = advance(armed(), obs(0, 999_000, 1_020_000)).signal
    assert only_tp.state == ACTIVE and only_tp.targets_hit == 0          # TP not credited on fill candle
    stop_too = advance(armed(), obs(0, 985_000, 1_004_000))
    assert [t.to_state for t in stop_too.transitions] == [ACTIVE, STOPPED_OUT]
    assert stop_too.signal.transitions[-1].reason == "STOP_HIT_ON_ENTRY_CANDLE"


# --------------------------------------------------------- pre-entry logic ---
def test_price_that_never_touches_entry_does_not_fill_or_jump():
    res = advance(armed(), obs(0, *NO_EVENT_WAITING))
    assert res.signal.state == WAITING_FOR_ENTRY and not res.changed and res.rejection is None


def test_price_running_to_tp1_without_a_fill_invalidates_instead_of_jumping_to_a_target():
    sig = advance(armed(), obs(0, 1_003_000, 1_045_000)).signal       # above entry, through TP1..TP3
    assert sig.state == INVALIDATED and sig.close_reason == "TP1_REACHED_BEFORE_ENTRY"
    assert sig.activated_at is None and sig.targets_hit == 0


def test_close_beyond_stop_before_entry_invalidates():
    sig = advance(armed(), obs(0, 985_000, 995_000, close=988_000)).signal
    assert sig.state == INVALIDATED and sig.close_reason == "STOP_LEVEL_BREACHED_BEFORE_ENTRY"
    assert advance(armed(), obs(0, 991_000, 995_000, close=993_000)).signal.state == WAITING_FOR_ENTRY


def test_short_pre_entry_invalidation_is_mirrored():
    assert advance(armed("SHORT"), obs(0, 955_000, 997_000)).signal.close_reason == "TP1_REACHED_BEFORE_ENTRY"
    assert advance(armed("SHORT"), obs(0, 1_005_000, 1_015_000, close=1_012_000)).signal.close_reason == \
        "STOP_LEVEL_BREACHED_BEFORE_ENTRY"


# ------------------------------------------------------------------ expiry ---
def test_unfilled_entry_expires_on_the_clock_with_reason_and_times():
    sig = armed()
    res = advance(sig, tick(ENTRY_DEADLINE - 1))
    assert res.signal.state == WAITING_FOR_ENTRY
    res = advance(res.signal, tick(ENTRY_DEADLINE))
    sig = res.signal
    assert sig.state == EXPIRED and sig.close_reason == "ENTRY_WINDOW_ELAPSED"
    assert sig.closed_at == ENTRY_DEADLINE and sig.activated_at is None


def test_created_signal_can_expire_but_not_use_price():
    sig = create_signal(scenario())
    res = advance(sig, obs(0, *ENTRY_TOUCH))
    assert res.rejection == ml.REJ_NOT_ARMED and res.signal.state == CREATED
    assert advance(sig, tick(ENTRY_DEADLINE)).signal.state == EXPIRED


@pytest.mark.parametrize("prep", [(), (TP1_RANGE,)])
def test_active_and_tp_states_expire_after_holding_period(prep):
    sig = to_active()
    for i, rng in enumerate(prep, start=1):
        sig = advance(sig, obs(i, *rng)).signal
    before = sig.state
    assert advance(sig, tick(EXPIRES - 1)).signal.state == before
    out = advance(sig, tick(EXPIRES)).signal
    assert out.state == EXPIRED and out.close_reason == "HOLDING_PERIOD_ELAPSED" and out.closed_at == EXPIRES
    assert out.activated_at == T0 + RES and out.created_at == T0 + 60


def test_candle_that_closes_after_the_deadline_is_not_used():
    res = advance(armed(), obs(8, *ENTRY_TOUCH))                     # closes T0+8100 > deadline T0+7200
    assert res.rejection == ml.REJ_DEADLINE
    assert res.signal.state == EXPIRED and res.signal.activated_at is None
    late = advance(to_active(), obs(96, 1_001_000, 1_030_000))       # would hit TP1+TP2 after expiry
    assert late.signal.state == EXPIRED and late.signal.targets_hit == 0


def test_candle_closing_exactly_on_the_entry_deadline_is_still_usable():
    sig = armed()
    res = advance(sig, obs(7, *ENTRY_TOUCH, lag=0))                   # close == deadline
    assert res.signal.state == ACTIVE                                 # fill wins; holding clock now applies


def test_stale_candle_is_ignored_but_the_clock_still_expires():
    res = advance(armed(), Observation(now_s=ENTRY_DEADLINE + 100, bar=bar(0, *ENTRY_TOUCH)))
    assert res.rejection == ml.REJ_STALE
    assert [t.to_state for t in res.transitions] == [EXPIRED]
    assert res.signal.activated_at is None


# -------------------------------------------- duplicates / order / staleness ---
def test_same_candle_twice_never_creates_a_second_event():
    sig = armed()
    first = advance(sig, obs(0, *ENTRY_TOUCH))
    again = advance(first.signal, obs(0, *ENTRY_TOUCH, lag=120))
    assert again.rejection == ml.REJ_DUPLICATE and not again.transitions
    assert again.signal.state == ACTIVE and len(again.signal.transitions) == len(first.signal.transitions)
    assert len(again.signal.processed_event_ids) == 1
    # even with different content for the same open time it is the same event
    changed = advance(first.signal, obs(0, 1_001_000, 1_030_000, lag=120))
    assert changed.rejection == ml.REJ_DUPLICATE and changed.signal.state == ACTIVE


def test_target_cannot_fire_twice_on_replay():
    sig, _ = run(to_active(), obs(1, *TP1_RANGE))
    again = advance(sig, obs(1, *TP1_RANGE, lag=60))
    assert again.rejection == ml.REJ_DUPLICATE
    assert sum(1 for t in again.signal.transitions if t.to_state == TP1_HIT) == 1


def test_late_older_candle_cannot_create_an_entry():
    sig, _ = run(armed(), obs(2, *NO_EVENT_WAITING))
    # candle 1 is delivered after candle 2 was seen: the candle is older, but the CLOCK is monotonic
    late = Observation(now_s=sig.last_now_s + 60, bar=bar(1, *ENTRY_TOUCH))
    res = advance(sig, late)
    assert res.rejection == ml.REJ_OUT_OF_ORDER
    assert res.signal.state == WAITING_FOR_ENTRY and res.signal.activated_at is None


def test_regressing_clock_takes_precedence_over_an_out_of_order_candle():
    sig, _ = run(armed(), obs(2, *NO_EVENT_WAITING))
    res = advance(sig, Observation(now_s=sig.last_now_s - 30, bar=bar(1, *ENTRY_TOUCH)))
    assert res.rejection == ml.REJ_CLOCK
    assert res.signal == sig and not res.transitions     # nothing moved, stored clock not regressed


def test_stale_boundary_and_future_and_pre_signal_candles():
    ok = advance(armed(), obs(0, *ENTRY_TOUCH, lag=1800))
    assert ok.signal.state == ACTIVE                                  # age == 2 bars is still fresh
    stale = advance(armed(), obs(0, *ENTRY_TOUCH, lag=1801))
    assert stale.rejection == ml.REJ_STALE and stale.signal.state == WAITING_FOR_ENTRY
    future = advance(armed(), Observation(now_s=T0 + 500, bar=bar(0, *ENTRY_TOUCH)))
    assert future.rejection == ml.REJ_FUTURE and future.signal.state == WAITING_FOR_ENTRY
    before = Observation(now_s=T0 + 100, bar=Bar(T0 - 900, D(1000000), D(1004000), D(999000), D(1000000), D(1)))
    assert advance(armed(), before).rejection == ml.REJ_BEFORE_SIGNAL


def test_stale_candle_cannot_hit_targets_or_stop_either():
    sig = to_active()
    for rng in (TP1_RANGE, (985_000, 1_003_000)):
        res = advance(sig, obs(1, *rng, lag=5000))
        assert res.rejection == ml.REJ_STALE and res.signal.state == ACTIVE and not res.transitions


@pytest.mark.parametrize("bad", [
    Bar(T0, 1_000_000.0, D(1004000), D(999000), D(1000000), D(1)),            # float
    Bar(T0, D(1000000), D(998000), D(999000), D(1000000), D(1)),               # high < low
    Bar(T0, D(1000000), D(1004000), D(999000), D(1005000), D(1)),              # close above high
    Bar(T0, D(0), D(1004000), D(0), D(1000000), D(1)),                         # non-positive
    Bar(T0, D("NaN"), D(1004000), D(999000), D(1000000), D(1)),                # non-finite
])
def test_corrupt_candles_are_rejected_without_state_change(bad):
    res = advance(armed(), Observation(now_s=T0 + 930, bar=bad))
    assert res.rejection == ml.REJ_CORRUPT and res.signal.state == WAITING_FOR_ENTRY and not res.transitions


def test_clock_cannot_go_backwards():
    sig = advance(armed(), tick(T0 + 2000)).signal
    res = advance(sig, tick(T0 + 1000))
    assert res.rejection == ml.REJ_CLOCK and res.signal == sig


def test_terminal_signals_ignore_everything():
    for sig in (advance(to_active(), obs(1, 985_000, 1_003_000)).signal, advance(armed(), tick(EXPIRES)).signal):
        assert sig.is_terminal
        for o in (obs(2, *TP3_RANGE), tick(EXPIRES + 10), Observation(now_s=T0 + 5000, opposite_1h_trend=True)):
            res = advance(sig, o)
            assert res.rejection == ml.REJ_TERMINAL and res.signal == sig and not res.transitions


# ---------------------------------------------- external futures: veto only ---
def ext(status="CONTRADICTED", strength="0.8", now_s=T0 + 100, age_ms=1000, **kw):
    as_of = kw.pop("as_of_ms", now_s * 1000 - age_ms)
    return ExternalConfirmation(status=status, direction="SHORT", strength=D(strength),
                                sources=("OKX", "BITGET"), as_of_ms=as_of, **kw)


def test_strong_fresh_external_contradiction_invalidates_before_entry_without_a_price():
    res = advance(armed(), tick(T0 + 100, external=ext()))
    sig = res.signal
    assert sig.state == INVALIDATED and sig.close_reason == "EXTERNAL_STRONGLY_CONTRADICTS"
    assert sig.transitions[-1].price is None and sig.transitions[-1].r_multiple is None
    assert advance(create_signal(scenario()), tick(T0 + 100, external=ext())).signal.state == INVALIDATED


@pytest.mark.parametrize("e, note", [
    (ext(strength="0.59"), None),
    (ext(status="CONFIRMED"), None),
    (ext(status="NEUTRAL"), None),
    (ext(status="UNAVAILABLE"), None),
    (ext(age_ms=901_000), "EXTERNAL_IGNORED_UNVERIFIED_OR_STALE"),
    (ext(as_of_ms=None), "EXTERNAL_IGNORED_UNVERIFIED_OR_STALE"),
    (ext(as_of_ms=(T0 + 100) * 1000 + 5000), "EXTERNAL_IGNORED_UNVERIFIED_OR_STALE"),
])
def test_weak_neutral_confirming_or_stale_external_data_is_ignored(e, note):
    res = advance(armed(), tick(T0 + 100, external=e))
    assert res.signal.state == WAITING_FOR_ENTRY and not res.transitions
    assert (note in res.notes) if note else True


def test_external_data_cannot_create_entries_fills_targets_or_stops():
    confirm = ext(status="CONFIRMED", strength="1")
    assert advance(armed(), tick(T0 + 100, external=confirm)).signal.state == WAITING_FOR_ENTRY
    active = to_active()
    out = advance(active, tick(T0 + 2000, external=ext(now_s=T0 + 2000))).signal
    assert out.state == ACTIVE and out.targets_hit == 0                       # no action after entry
    assert "EXTERNAL_CONTRADICTION_RECORDED_NO_ACTION_AFTER_ENTRY" in out.notes
    price_fields = {f.name for f in dataclasses.fields(ExternalConfirmation)}
    assert not {"price", "entry", "stop", "mark_price", "last_price", "bid", "ask"} & price_fields


def test_levels_never_change_whatever_the_external_input_says():
    sig = armed()
    out = advance(sig, tick(T0 + 100, external=ext(status="CONFIRMED"))).signal
    assert (out.entry, out.stop_loss, out.take_profits) == (sig.entry, sig.stop_loss, sig.take_profits)


# ------------------------------------------------------ 1h trend invalidation ---
def test_opposite_1h_trend_invalidates_an_open_signal_at_the_candle_close():
    res = advance(to_active(), obs(1, 997_000, 1_004_000, close=998_000, opposite_1h_trend=True))
    sig = res.signal
    assert sig.state == INVALIDATED and sig.close_reason == "OPPOSITE_1H_TREND"
    assert sig.transitions[-1].price == D("998000") and sig.transitions[-1].r_multiple == D("-0.2")


def test_price_events_take_precedence_over_the_trend_flag():
    res = advance(to_active(), obs(1, 985_000, 1_003_000, opposite_1h_trend=True))
    assert res.signal.state == STOPPED_OUT


def test_trend_flag_without_an_accepted_candle_is_ignored():
    res = advance(to_active(), obs(1, 997_000, 1_004_000, lag=5000, opposite_1h_trend=True))
    assert res.signal.state == ACTIVE and "TREND_FLAG_IGNORED_WITHOUT_ACCEPTED_BAR" in res.notes
    assert advance(to_active(), Observation(now_s=T0 + 2000, opposite_1h_trend=True)).signal.state == ACTIVE


# ------------------------------------------ recorded times and end reasons ---
@pytest.mark.parametrize("make, state, reason, closed_at", [
    (lambda: advance(to_active(), obs(1, 985_000, 1_003_000)).signal, STOPPED_OUT, "STOP_HIT", T0 + 2 * RES),
    (lambda: advance(armed(), obs(0, 1_003_000, 1_045_000)).signal, INVALIDATED, "TP1_REACHED_BEFORE_ENTRY", T0 + RES),
    (lambda: advance(armed(), tick(ENTRY_DEADLINE)).signal, EXPIRED, "ENTRY_WINDOW_ELAPSED", ENTRY_DEADLINE),
    (lambda: advance(to_active(), tick(EXPIRES)).signal, EXPIRED, "HOLDING_PERIOD_ELAPSED", EXPIRES),
    (lambda: run(to_active(), obs(1, *TP1_RANGE), obs(2, *TP2_RANGE), obs(3, *TP3_RANGE))[0], TP3_HIT,
     "ALL_TARGETS_HIT", T0 + 4 * RES),
])
def test_every_ending_records_who_when_and_why(make, state, reason, closed_at):
    sig = make()
    assert (sig.state, sig.close_reason, sig.closed_at) == (state, reason, closed_at)
    assert sig.created_at == T0 + 60 and sig.expires_at == EXPIRES
    assert sig.transitions[-1].to_state == state and sig.transitions[-1].reason == reason
    assert sig.transitions[-1].at == closed_at


# -------------------------------------------------------- Decimal / purity ---
def test_everything_numeric_is_decimal_and_serialises_without_floats():
    sig, _ = run(to_active(), obs(1, *TP1_RANGE), obs(2, 985_000, 1_005_000))

    def walk(x):
        assert not isinstance(x, float)
        if isinstance(x, dict):
            [walk(v) for v in x.values()]
        elif isinstance(x, (list, tuple)):
            [walk(v) for v in x]
    walk(sig.to_dict())
    assert all(isinstance(t.price, D) and isinstance(t.r_multiple, D) for t in sig.transitions[1:])
    d = sig.to_dict()
    assert d["entry"] == "1000000" and d["target_r"] == ["1.5", "2.5", "4"] and d["state"] == STOPPED_OUT


def test_r_multiples_use_exact_decimal_arithmetic():
    sc = scenario(entry=D("1000003"), stop_loss=D("990001"), take_profits=[D("1015004"), D("1025005"), D("1040006")])
    sig = create_signal(sc)
    assert sig.risk_distance == D("10002")
    assert sig.r_multiple(D("1015004")) == D("15001") / D("10002")


def test_advance_is_pure_and_signals_are_immutable():
    sig = armed()
    snapshot = (sig.state, sig.transitions, sig.processed_event_ids, sig.last_now_s)
    advance(sig, obs(0, *ENTRY_TOUCH))
    assert (sig.state, sig.transitions, sig.processed_event_ids, sig.last_now_s) == snapshot
    with pytest.raises(dataclasses.FrozenInstanceError):
        sig.state = ACTIVE
    assert advance(sig, obs(0, *ENTRY_TOUCH)).signal == advance(sig, obs(0, *ENTRY_TOUCH)).signal   # deterministic


def test_non_int_clock_is_refused():
    with pytest.raises(LifecycleError):
        advance(armed(), Observation(now_s=1.5e9))


def test_safety_flags_hold_in_every_state_and_module_has_no_io():
    for st in STATES:
        s = _sig_in(st)
        assert (s.mode, s.dry_run, s.live_trading_enabled, s.execution_authorized) == ("PAPER_ONLY", True, False, False)
        assert s.to_dict()["live_trading_enabled"] is False
    src = inspect.getsource(ml)
    for token in ("sqlite3", "requests", "urllib", "socket", "subprocess", "open(", "import os", "place_order"):
        assert token not in src


# ------------------------------------- integration with the real scenario engine ---
def _real_scenario(side):
    from test_margin_scenario import CFG, LONG_BARS, SHORT_BARS, snap
    sc = build_scenario(CFG, snap(LONG_BARS if side == "LONG" else SHORT_BARS))
    assert sc.direction == side, (sc.direction, sc.reason)
    return sc


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_real_scenario_flows_through_the_lifecycle_using_only_its_own_nobitex_levels(side):
    sc = _real_scenario(side)
    sig = arm(create_signal(sc), sc.analysis_ts)
    assert (sig.entry, sig.stop_loss, sig.take_profits) == (sc.entry, sc.stop_loss, tuple(sc.take_profits))
    assert sig.signal_id == sc.signal_id and sig.expires_at == sc.expires_at
    assert sig.risk_distance == abs(sc.entry - sc.stop_loss)
    t0, one = sc.analysis_bar_close_ts, D(1)

    def candle(i, lo, hi):
        mid = (lo + hi) / 2
        return Observation(now_s=t0 + RES * (i + 1) + 30, bar=Bar(t0 + RES * i, mid, hi, lo, mid, D(10)))

    sign = 1 if side == "LONG" else -1
    entry, tp1 = sig.entry, sig.take_profits[0]
    lo, hi = sorted((entry - one, entry + one))
    sig = advance(sig, candle(0, lo, hi)).signal
    assert sig.state == ACTIVE and sig.transitions[-1].price == entry
    lo, hi = sorted((entry, tp1))
    sig = advance(sig, candle(1, lo, hi)).signal
    assert sig.state == TP1_HIT and sig.transitions[-1].r_multiple == sig.r_multiple(tp1) == D("1.5") * 1
    assert sign in (1, -1)
    assert (sig.mode, sig.dry_run, sig.live_trading_enabled) == ("PAPER_ONLY", True, False)


def test_non_directional_real_scenario_cannot_start_a_lifecycle():
    from test_margin_scenario import CFG, LONG_BARS, snap
    sc = build_scenario(CFG, snap(LONG_BARS, lineage=False))
    assert sc.direction == "INSUFFICIENT_DATA"
    with pytest.raises(LifecycleError):
        create_signal(sc)
