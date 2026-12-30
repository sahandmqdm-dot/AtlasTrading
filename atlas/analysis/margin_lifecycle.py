"""Paper-only Signal Lifecycle for the Nobitex Margin scenario engine (pure; no I/O, no orders).

A LONG/SHORT MarginScenario becomes a SignalLifecycle that is advanced ONLY by completed Nobitex
15m candles (prices) and by the clock. External futures data (ExternalConfirmation) can at most
invalidate a signal that has not been entered yet; it never supplies a price, an entry, a fill, a
target or a stop. All price/risk arithmetic is Decimal. Nothing here can create or send an order.

States: CREATED -> WAITING_FOR_ENTRY -> ACTIVE -> TP1_HIT -> TP2_HIT -> TP3_HIT
        and STOPPED_OUT / INVALIDATED / EXPIRED. TP3_HIT, STOPPED_OUT, INVALIDATED, EXPIRED are terminal.

Paper-simulation assumptions (explicit, never presented as exchange evidence):
  * Entry is filled when a completed candle's range touches the entry price (no slippage modeled).
  * Intrabar order is unknown, so ties resolve conservatively: stop before targets; on the entry
    candle only the stop can fire (targets are not credited on the candle that filled the entry).
  * A candle whose close time is after the relevant deadline is not used: the deadline wins.
  * Every event is recorded once; replays, out-of-order, stale, future and corrupt candles are
    rejected without changing state.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal, localcontext
from typing import Any

from atlas.analysis.margin_indicators import Bar
from atlas.analysis.margin_risk import DRY_RUN, LIVE_TRADING_ENABLED, MODE
from atlas.analysis.margin_scenario import (
    LONG, RES_15M, SHORT, ExternalConfirmation, MarginScenario, ScenarioParams,
)

D = Decimal

CREATED, WAITING_FOR_ENTRY, ACTIVE = "CREATED", "WAITING_FOR_ENTRY", "ACTIVE"
TP1_HIT, TP2_HIT, TP3_HIT = "TP1_HIT", "TP2_HIT", "TP3_HIT"
STOPPED_OUT, INVALIDATED, EXPIRED = "STOPPED_OUT", "INVALIDATED", "EXPIRED"
STATES = (CREATED, WAITING_FOR_ENTRY, ACTIVE, TP1_HIT, TP2_HIT, TP3_HIT, STOPPED_OUT, INVALIDATED, EXPIRED)
TERMINAL_STATES = frozenset({TP3_HIT, STOPPED_OUT, INVALIDATED, EXPIRED})
_TP_STATES = (TP1_HIT, TP2_HIT, TP3_HIT)

_ENDINGS = (INVALIDATED, EXPIRED)
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    CREATED: frozenset({WAITING_FOR_ENTRY, *_ENDINGS}),
    WAITING_FOR_ENTRY: frozenset({ACTIVE, *_ENDINGS}),
    ACTIVE: frozenset({TP1_HIT, STOPPED_OUT, *_ENDINGS}),
    TP1_HIT: frozenset({TP2_HIT, STOPPED_OUT, *_ENDINGS}),
    TP2_HIT: frozenset({TP3_HIT, STOPPED_OUT, *_ENDINGS}),
    TP3_HIT: frozenset(),
    STOPPED_OUT: frozenset(),
    INVALIDATED: frozenset(),
    EXPIRED: frozenset(),
}

# Rejection reasons (an observation that is rejected never moves price-driven state).
# Precedence in advance(): TERMINAL_STATE, then CLOCK_REGRESSION (the observation's clock is invalid,
# so the whole observation is refused, including clock-driven expiry), then the candle checks:
# CORRUPT_BAR, DUPLICATE_EVENT, OUT_OF_ORDER, BAR_BEFORE_SIGNAL, FUTURE_BAR, STALE_DATA, NOT_ARMED,
# BAR_AFTER_DEADLINE.
REJ_TERMINAL = "TERMINAL_STATE"
REJ_NOT_ARMED = "NOT_ARMED"
REJ_STALE = "STALE_DATA"
REJ_FUTURE = "FUTURE_BAR"
REJ_DUPLICATE = "DUPLICATE_EVENT"
REJ_OUT_OF_ORDER = "OUT_OF_ORDER"
REJ_BEFORE_SIGNAL = "BAR_BEFORE_SIGNAL"
REJ_CORRUPT = "CORRUPT_BAR"
REJ_CLOCK = "CLOCK_REGRESSION"
REJ_DEADLINE = "BAR_AFTER_DEADLINE"


class LifecycleError(ValueError):
    """Invalid signal definition or invalid lifecycle operation."""


class IllegalTransition(LifecycleError):
    """A state change that the transition table does not allow."""


@dataclass(frozen=True)
class LifecycleConfig:
    freshness_multiple: int = 2          # a candle is stale if closed > multiple * 15m ago
    entry_expiry_bars: int = 8           # unfilled entry expires this many 15m bars after creation
    external_veto_strength: Decimal = D("0.6")
    external_max_age_s: int = 900

    @classmethod
    def from_params(cls, p: ScenarioParams) -> "LifecycleConfig":
        return cls(freshness_multiple=p.freshness_multiple, entry_expiry_bars=p.entry_expiry_bars,
                   external_veto_strength=p.external_veto_strength)


@dataclass(frozen=True)
class Transition:
    from_state: str
    to_state: str
    at: int                              # epoch seconds: candle close time or clock time
    reason: str
    event_id: str
    price: Decimal | None = None         # Nobitex-derived level/close that caused it, else None
    r_multiple: Decimal | None = None    # GROSS paper R at `price` (fees UNAVAILABLE), else None


@dataclass(frozen=True)
class SignalLifecycle:
    signal_id: str
    symbol: str
    side: str
    entry: Decimal
    stop_loss: Decimal
    take_profits: tuple[Decimal, Decimal, Decimal]
    created_at: int
    signal_bar_close_ts: int
    entry_deadline_at: int
    expires_at: int
    state: str = CREATED
    activated_at: int | None = None
    closed_at: int | None = None
    close_reason: str | None = None
    last_bar_close_ts: int | None = None
    last_now_s: int | None = None
    processed_event_ids: frozenset[str] = frozenset()
    transitions: tuple[Transition, ...] = ()
    notes: tuple[str, ...] = ()
    exchange: str = "Nobitex"
    market_type: str = "MARGIN"
    price_source: str = "NOBITEX_NATIVE"
    mode: str = MODE
    dry_run: bool = DRY_RUN
    live_trading_enabled: bool = LIVE_TRADING_ENABLED
    execution_authorized: bool = False

    @property
    def risk_distance(self) -> Decimal:
        return abs(self.entry - self.stop_loss)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def targets_hit(self) -> int:
        return sum(1 for t in self.transitions if t.to_state in _TP_STATES)

    def r_multiple(self, price: Decimal) -> Decimal:
        with localcontext() as ctx:            # no intermediate rounding: subtract, then divide
            ctx.prec = 60
            move = price - self.entry if self.side == LONG else self.entry - price
            ratio = move / abs(self.entry - self.stop_loss)
        return +ratio                          # single rounding to the caller's precision

    def target_r(self) -> tuple[Decimal, ...]:
        return tuple(self.r_multiple(tp) for tp in self.take_profits)

    def to_dict(self) -> dict[str, Any]:
        def conv(v: Any) -> Any:
            if isinstance(v, Decimal):
                return format(v, "f")
            if isinstance(v, dict):
                return {k: conv(x) for k, x in v.items()}
            if isinstance(v, (list, tuple, frozenset)):
                items = sorted(v) if isinstance(v, frozenset) else v
                return [conv(x) for x in items]
            if isinstance(v, Transition):
                return conv(v.__dict__)
            return v
        out = {k: conv(v) for k, v in self.__dict__.items()}
        out["risk_distance"] = conv(self.risk_distance)
        out["target_r"] = conv(self.target_r())
        out["is_terminal"] = self.is_terminal
        return out


@dataclass(frozen=True)
class Observation:
    """One look at the market. `bar` is a COMPLETED Nobitex 15m candle (IRR); `now_s` is the clock."""
    now_s: int
    bar: Bar | None = None
    external: ExternalConfirmation | None = None   # confirmation only: may veto pre-entry, never a price
    opposite_1h_trend: bool = False                # Nobitex-derived 1h trend flip (needs an accepted bar)


@dataclass(frozen=True)
class StepResult:
    signal: SignalLifecycle
    transitions: tuple[Transition, ...] = ()
    rejection: str | None = None                   # why the candle (or whole observation) was not used
    notes: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.transitions)


# ----------------------------------------------------------------- creation ---
def _dec(value: Any, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal) or not value.is_finite():
        raise LifecycleError(f"{name} must be a finite Decimal")
    return value


def create_signal(sc: MarginScenario, *, config: LifecycleConfig | None = None) -> SignalLifecycle:
    """Build a CREATED lifecycle from a LONG/SHORT scenario. Anything else is refused, not repaired."""
    cfg = config or LifecycleConfig()
    if sc.direction not in (LONG, SHORT):
        raise LifecycleError(f"only LONG/SHORT scenarios have a lifecycle, got {sc.direction}")
    if (sc.mode, sc.dry_run, sc.live_trading_enabled) != (MODE, True, False):
        raise LifecycleError("scenario is not PAPER_ONLY / dry_run / live_trading_enabled=false")
    if sc.exchange != "Nobitex" or sc.market_type != "MARGIN":
        raise LifecycleError("scenario must be a Nobitex MARGIN scenario")
    if not sc.signal_id or sc.analysis_bar_close_ts is None or sc.expires_at is None:
        raise LifecycleError("scenario lacks signal_id / analysis_bar_close_ts / expires_at")
    for name, value in (("analysis_ts", sc.analysis_ts), ("analysis_bar_close_ts", sc.analysis_bar_close_ts),
                        ("expires_at", sc.expires_at)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise LifecycleError(f"{name} must be an int epoch second")
    entry, stop = _dec(sc.entry, "entry"), _dec(sc.stop_loss, "stop_loss")
    if len(sc.take_profits) != 3:
        raise LifecycleError("exactly three take-profit levels are required")
    tps = tuple(_dec(t, f"take_profits[{i}]") for i, t in enumerate(sc.take_profits))
    ordered = stop < entry < tps[0] < tps[1] < tps[2] if sc.direction == LONG else \
        stop > entry > tps[0] > tps[1] > tps[2]
    if not ordered or stop <= 0 or min(tps) <= 0:
        raise LifecycleError("levels must be positive and ordered stop < entry < TP1 < TP2 < TP3 "
                             "(mirrored for SHORT)")
    if sc.expires_at <= sc.analysis_bar_close_ts:
        raise LifecycleError("expires_at must be after the analysis bar close")
    deadline = min(sc.analysis_bar_close_ts + cfg.entry_expiry_bars * RES_15M, sc.expires_at)
    return SignalLifecycle(
        signal_id=sc.signal_id, symbol=sc.symbol, side=sc.direction, entry=entry, stop_loss=stop,
        take_profits=tps, created_at=sc.analysis_ts, signal_bar_close_ts=sc.analysis_bar_close_ts,
        entry_deadline_at=deadline, expires_at=sc.expires_at)


# --------------------------------------------------------------- transitions ---
def can_transition(from_state: str, to_state: str) -> bool:
    return to_state in ALLOWED_TRANSITIONS.get(from_state, frozenset())


def transition(sig: SignalLifecycle, to_state: str, *, at: int, reason: str, event_id: str,
               price: Decimal | None = None) -> SignalLifecycle:
    """Apply ONE table-checked transition. Illegal jumps and any move out of a terminal state raise."""
    if to_state not in STATES or sig.state not in STATES:
        raise IllegalTransition(f"unknown state: {sig.state} -> {to_state}")
    if not can_transition(sig.state, to_state):
        raise IllegalTransition(f"{sig.state} -> {to_state} is not allowed")
    if not reason or not event_id or isinstance(at, bool) or not isinstance(at, int):
        raise LifecycleError("transition needs int `at`, a reason and an event_id")
    if price is not None:
        _dec(price, "price")
    r = None if price is None else sig.r_multiple(price)
    rec = Transition(sig.state, to_state, at, reason, event_id, price, r)
    terminal = to_state in TERMINAL_STATES
    return replace(
        sig, state=to_state, transitions=sig.transitions + (rec,),
        activated_at=at if to_state == ACTIVE else sig.activated_at,
        closed_at=at if terminal else sig.closed_at,
        close_reason=reason if terminal else sig.close_reason)


def arm(sig: SignalLifecycle, now_s: int) -> SignalLifecycle:
    """CREATED -> WAITING_FOR_ENTRY. Calling it again (or from any other state) raises."""
    return transition(sig, WAITING_FOR_ENTRY, at=now_s, reason="ARMED", event_id=f"{sig.signal_id}:arm")


# ------------------------------------------------------------------ advance ---
def _bar_problem(bar: Any) -> str | None:
    if not isinstance(bar, Bar) or isinstance(bar.ts, bool) or not isinstance(bar.ts, int):
        return "NOT_A_BAR"
    vals = (bar.o, bar.h, bar.l, bar.c, bar.v)
    if any(isinstance(v, bool) or not isinstance(v, Decimal) or not v.is_finite() for v in vals):
        return "NON_DECIMAL_OR_NON_FINITE"
    if min(bar.o, bar.h, bar.l, bar.c) <= 0 or bar.v < 0:
        return "NON_POSITIVE_VALUE"
    if bar.l > min(bar.o, bar.c) or bar.h < max(bar.o, bar.c):
        return "INCONSISTENT_OHLC"
    return None


def _external_vetoes(sig: SignalLifecycle, ext: ExternalConfirmation | None, now_s: int,
                     cfg: LifecycleConfig, notes: list[str]) -> bool:
    if ext is None or ext.status != "CONTRADICTED":
        return False
    if ext.strength is None or ext.strength < cfg.external_veto_strength:
        return False
    age_ms = None if ext.as_of_ms is None else now_s * 1000 - ext.as_of_ms
    if age_ms is None or age_ms < 0 or age_ms > cfg.external_max_age_s * 1000:
        notes.append("EXTERNAL_IGNORED_UNVERIFIED_OR_STALE")
        return False
    return True


def advance(sig: SignalLifecycle, obs: Observation, *, config: LifecycleConfig | None = None) -> StepResult:
    """Pure step: returns a NEW lifecycle; the input is never modified."""
    cfg = config or LifecycleConfig()
    if sig.is_terminal:
        return StepResult(sig, rejection=REJ_TERMINAL)
    if isinstance(obs.now_s, bool) or not isinstance(obs.now_s, int):
        raise LifecycleError("now_s must be an int epoch second")
    if sig.last_now_s is not None and obs.now_s < sig.last_now_s:
        return StepResult(sig, rejection=REJ_CLOCK)

    notes: list[str] = []
    rejection: str | None = None
    new: list[Transition] = []
    cur = replace(sig, last_now_s=obs.now_s)
    now = obs.now_s

    def go(to_state: str, at: int, reason: str, event_id: str, price: Decimal | None = None) -> None:
        nonlocal cur
        before = len(cur.transitions)
        cur = transition(cur, to_state, at=at, reason=reason, event_id=event_id, price=price)
        new.extend(cur.transitions[before:])

    def deadline() -> int:
        return cur.entry_deadline_at if cur.state in (CREATED, WAITING_FOR_ENTRY) else cur.expires_at

    # ---- 1. decide whether the candle may be used ------------------------------------
    bar = obs.bar
    usable: Bar | None = None
    bar_close, event_id = 0, ""
    if bar is not None:
        problem = _bar_problem(bar)
        if problem:
            rejection = REJ_CORRUPT
            notes.append(problem)
        else:
            bar_close = bar.ts + RES_15M
            event_id = f"{sig.signal_id}:{bar.ts}"
            if event_id in sig.processed_event_ids:
                rejection = REJ_DUPLICATE
            elif sig.last_bar_close_ts is not None and bar_close <= sig.last_bar_close_ts:
                rejection = REJ_OUT_OF_ORDER
            elif bar.ts < sig.signal_bar_close_ts:
                rejection = REJ_BEFORE_SIGNAL
            elif bar_close > now:
                rejection = REJ_FUTURE
            elif now - bar_close > cfg.freshness_multiple * RES_15M:
                rejection = REJ_STALE
            elif cur.state == CREATED:
                rejection = REJ_NOT_ARMED
            elif bar_close > deadline():
                rejection = REJ_DEADLINE          # the deadline wins; handled by the clock step below
            else:
                usable = bar

    # ---- 2. price-driven events from a usable candle ---------------------------------
    if usable is not None:
        cur = replace(cur, processed_event_ids=cur.processed_event_ids | {event_id},
                      last_bar_close_ts=bar_close)
        long = cur.side == LONG
        entry, stop, tps = cur.entry, cur.stop_loss, cur.take_profits
        stop_hit = usable.l <= stop if long else usable.h >= stop
        reached = (lambda tp: usable.h >= tp) if long else (lambda tp: usable.l <= tp)

        if cur.state == WAITING_FOR_ENTRY:
            if usable.l <= entry <= usable.h:
                go(ACTIVE, bar_close, "ENTRY_TOUCHED", event_id, entry)
                if stop_hit:                       # targets are not credited on the entry candle
                    go(STOPPED_OUT, bar_close, "STOP_HIT_ON_ENTRY_CANDLE", event_id, stop)
            elif reached(tps[0]):
                go(INVALIDATED, bar_close, "TP1_REACHED_BEFORE_ENTRY", event_id, usable.c)
            elif (usable.c <= stop) if long else (usable.c >= stop):
                go(INVALIDATED, bar_close, "STOP_LEVEL_BREACHED_BEFORE_ENTRY", event_id, usable.c)
        else:                                      # ACTIVE / TP1_HIT / TP2_HIT
            if stop_hit:                           # stop first: intrabar order is unknown
                go(STOPPED_OUT, bar_close, "STOP_HIT", event_id, stop)
            else:
                while cur.state in (ACTIVE, TP1_HIT, TP2_HIT):
                    idx = 0 if cur.state == ACTIVE else _TP_STATES.index(cur.state) + 1
                    if not reached(tps[idx]):
                        break
                    go(_TP_STATES[idx], bar_close, "ALL_TARGETS_HIT" if idx == 2 else f"TP{idx + 1}_REACHED",
                       event_id, tps[idx])
        if not cur.is_terminal and obs.opposite_1h_trend:
            go(INVALIDATED, bar_close, "OPPOSITE_1H_TREND", event_id, usable.c)
    elif obs.opposite_1h_trend and bar is not None:
        notes.append("TREND_FLAG_IGNORED_WITHOUT_ACCEPTED_BAR")

    # ---- 3. external confirmation: may veto before entry, never moves price ----------
    if not cur.is_terminal and cur.state in (CREATED, WAITING_FOR_ENTRY):
        if _external_vetoes(cur, obs.external, now, cfg, notes):
            go(INVALIDATED, now, "EXTERNAL_STRONGLY_CONTRADICTS", f"{sig.signal_id}:external:{now}")
    elif obs.external is not None and obs.external.status == "CONTRADICTED" and not cur.is_terminal:
        notes.append("EXTERNAL_CONTRADICTION_RECORDED_NO_ACTION_AFTER_ENTRY")

    # ---- 4. clock-driven expiry -------------------------------------------------------
    if not cur.is_terminal and now >= deadline():
        reason = "ENTRY_WINDOW_ELAPSED" if cur.state in (CREATED, WAITING_FOR_ENTRY) else "HOLDING_PERIOD_ELAPSED"
        go(EXPIRED, now, reason, f"{sig.signal_id}:clock:{now}")

    if notes:
        cur = replace(cur, notes=cur.notes + tuple(notes))
    return StepResult(cur, tuple(new), rejection, tuple(notes))
