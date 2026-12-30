"""Paper-only Nobitex Margin scenario engine (pure; no I/O, no orders).

Core analysis uses Nobitex-native candles, order book and margin catalog only.
External venues (OKX/Bitget/Bybit) may only *confirm or contradict* direction,
trend strength, volatility and derivatives context; they never supply prices,
entry, stop or targets. Every output is research/paper (see margin_risk).

A direction is emitted only if all gates pass; otherwise the result is WAIT,
NO_TRADE or INSUFFICIENT_DATA and NO price levels are shown (nothing is made up).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import Any, Sequence

from atlas.analysis import margin_indicators as mi
from atlas.analysis.margin_indicators import Bar
from atlas.analysis.margin_risk import (
    DRY_RUN, LIVE_TRADING_ENABLED, MODE, UNAVAILABLE, RiskConfig, band_depth,
    compute_risk_plan, normalize_book, select_direction,
)

D = Decimal
RES_15M, RES_1H, RES_4H = 900, 3600, 14400
LONG, SHORT = "LONG", "SHORT"
_GRADES = {"C": 0, "B": 1, "A": 2}


@dataclass(frozen=True)
class ScenarioParams:
    """Engineering thresholds. Uncalibrated heuristics, not statistical claims."""
    min_bars_15m: int = 80
    freshness_multiple: int = 2
    atr_period: int = 14
    er_trend_threshold: Decimal = D("0.30")
    stop_floor_atr: tuple[Decimal, Decimal, Decimal] = (D("1.0"), D("1.25"), D("1.5"))  # LOW, NORMAL, HIGH vol
    stop_buffer_atr: Decimal = D("0.5")
    max_stop_atr: Decimal = D("3.0")
    min_stop_atr: Decimal = D("0.8")
    tp_multiples: tuple[Decimal, Decimal, Decimal] = (D("1.5"), D("2.5"), D("4.0"))
    min_rr_tp1: Decimal = D("1.5")
    min_room_r: Decimal = D("1.0")
    min_entry_grade: str = "B"
    max_spread_bps: Decimal = D("30")
    min_liquidity_share: Decimal = D("0.5")
    entry_expiry_bars: int = 8          # unfilled limit entries expire after this many 15m bars
    max_holding_bars: int = 96          # 24h after fill
    max_catalog_age_s: int = 86400
    max_opposing_share: Decimal = D("0.35")
    max_price_divergence: Decimal = D("0.05")
    external_veto_strength: Decimal = D("0.6")
    book_band_bps: Decimal = D("25")
    imbalance_threshold: Decimal = D("0.2")
    trend_15m: tuple[int, int] = (20, 50)    # EMA fast/slow on completed 15m bars
    trend_1h: tuple[int, int] = (5, 12)      # resampled from 15m (fully populated hours only)
    trend_4h: tuple[int, int] = (3, 6)       # resampled from 15m; optional, UNAVAILABLE when history is short
    swing_k: int = 2


@dataclass(frozen=True)
class CatalogInfo:
    max_leverage: Decimal | None = None
    buy_enabled: bool | None = None
    sell_enabled: bool | None = None
    age_s: int | None = None
    timestamp_basis: str | None = None


@dataclass(frozen=True)
class ExternalConfirmation:
    """Confirmation context from non-Nobitex venues. Never a source of prices."""
    status: str = UNAVAILABLE                # CONFIRMED | CONTRADICTED | NEUTRAL | UNAVAILABLE
    direction: str | None = None
    strength: Decimal | None = None          # 0..1
    sources: tuple[str, ...] = ()
    detail: tuple[tuple[str, str], ...] = ()
    as_of_ms: int | None = None


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    now_s: int
    bars_15m: tuple[Bar, ...]                # completed Nobitex candles, IRR
    lineage_verified: bool
    bids: tuple[Any, ...] = ()
    asks: tuple[Any, ...] = ()
    book_age_s: Decimal | None = None
    catalog: CatalogInfo = field(default_factory=CatalogInfo)
    external: ExternalConfirmation = field(default_factory=ExternalConfirmation)


@dataclass
class MarginScenario:
    symbol: str
    analysis_ts: int
    exchange: str = "Nobitex"
    market_type: str = "MARGIN"
    mode: str = MODE
    dry_run: bool = DRY_RUN
    live_trading_enabled: bool = LIVE_TRADING_ENABLED
    direction: str = "INSUFFICIENT_DATA"     # LONG | SHORT | WAIT | NO_TRADE | INSUFFICIENT_DATA
    reason: str = ""
    signal_id: str | None = None
    analysis_bar_close_ts: int | None = None
    entry_zone: tuple[Decimal, Decimal] | None = None
    entry: Decimal | None = None
    entry_order_type: str | None = None
    stop_loss: Decimal | None = None
    take_profits: list[Decimal] = field(default_factory=list)
    gross_rr: list[Decimal] = field(default_factory=list)
    holding_period: str | None = None
    expires_at: int | None = None
    max_holding_bars: int | None = None
    invalidation: list[str] = field(default_factory=list)
    invalidation_rules: dict[str, Any] = field(default_factory=dict)
    regime: str | None = None
    volatility_regime: str | None = None
    long_score: Decimal | None = None
    short_score: Decimal | None = None
    evidence: list[dict[str, Any]] = field(default_factory=list)
    entry_quality: dict[str, Any] | None = None
    gates: list[dict[str, str]] = field(default_factory=list)
    risk_plan: dict[str, Any] | None = None
    external: dict[str, Any] = field(default_factory=dict)
    confidence: str = UNAVAILABLE
    confidence_reason: str = "NO_STATISTICAL_CALIBRATION"
    data_quality: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def evidence_for(self) -> list[dict[str, Any]]:
        return [e for e in self.evidence if e["supports"] == self.direction]

    def evidence_against(self) -> list[dict[str, Any]]:
        opposite = SHORT if self.direction == LONG else LONG if self.direction == SHORT else None
        return [e for e in self.evidence if opposite and e["supports"] == opposite]

    def to_dict(self) -> dict[str, Any]:
        def conv(v: Any) -> Any:
            if isinstance(v, Decimal):
                return format(v, "f")
            if isinstance(v, dict):
                return {k: conv(x) for k, x in v.items()}
            if isinstance(v, (list, tuple)):
                return [conv(x) for x in v]
            return v
        out = {k: conv(v) for k, v in self.__dict__.items()}
        out["evidence_for"] = conv(self.evidence_for())
        out["evidence_against"] = conv(self.evidence_against())
        return out


# ------------------------------------------------------------------ helpers ---
def _s(value: Decimal | None, places: str = "0.0001") -> str:
    return UNAVAILABLE if value is None else format(value.quantize(D(places)), "f")


def _gate(gid: str, name: str, status: str, severity: str, reason: str = "") -> dict[str, str]:
    return {"id": gid, "name": name, "status": status, "severity": severity, "reason": reason}


def _ev(eid: str, tf: str, supports: str, weight: Decimal, value: str, label: str = "COMPUTED",
        note: str = "") -> dict[str, Any]:
    return {"id": eid, "tf": tf, "supports": supports, "weight": weight, "value": value,
            "label": label, "note": note}


def _trend(bars: Sequence[Bar], fast: int, slow: int) -> dict[str, Any] | None:
    closes = [b.c for b in bars]
    if len(closes) < slow:
        return None
    ef, es = mi.ema(closes, fast)[-1], mi.ema(closes, slow)[-1]
    close = closes[-1]
    if close > es and ef > es:
        side = LONG
    elif close < es and ef < es:
        side = SHORT
    else:
        side = "NEUTRAL"
    return {"trend": side, "fast": ef, "slow": es, "close": close, "fast_n": fast, "slow_n": slow}


def _vol_regime(bars: Sequence[Bar], atr_series: Sequence[Decimal | None]) -> str | None:
    pct = [a / b.c for a, b in zip(atr_series, bars) if a is not None and b.c > 0]
    if len(pct) < 50:
        return None
    rank = mi.percentile_rank(pct[:-1], pct[-1])
    if rank is None:
        return None
    if rank > D("0.95"):
        return "EXTREME"
    if rank > D("0.75"):
        return "HIGH"
    return "LOW" if rank < D("0.25") else "NORMAL"


def _last_leg(pivots: Sequence[mi.Swing], side: str) -> tuple[mi.Swing, mi.Swing] | None:
    """LONG: (swing low, later swing high). SHORT: (swing high, later swing low)."""
    end_kind, start_kind = ("H", "L") if side == LONG else ("L", "H")
    ends = [s for s in pivots if s.kind == end_kind]
    if not ends:
        return None
    end = ends[-1]
    starts = [s for s in pivots if s.kind == start_kind and s.index < end.index]
    return (starts[-1], end) if starts else None


def _exact_levels(side: str, entry: Decimal, stop: Decimal,
                  multiples: Sequence[Decimal]) -> tuple[Decimal, list[Decimal]]:
    """Risk distance and target prices computed WITHOUT intermediate rounding.

    Each target is then an exact multiple of the risk distance, so the R recomputed from the
    published prices equals the nominal multiple (gross_rr) instead of drifting at the 28th digit.
    """
    with localcontext() as ctx:
        ctx.prec = 60
        dist = abs(entry - stop)
        sign = 1 if side == LONG else -1
        return dist, [entry + sign * m * dist for m in multiples]


def _early(sc: MarginScenario, gates: list[dict[str, str]], direction: str, reason: str,
           dq: dict[str, Any]) -> MarginScenario:
    sc.direction, sc.reason, sc.gates, sc.data_quality = direction, reason, gates, dq
    sc.notes.append("NO_PRICE_LEVELS_WITHOUT_VALID_DATA")
    return sc


# ------------------------------------------------------------- entry point ---
# Evaluation order == listing order. A failing gate stops the run; later gates are NOT_EVALUATED.
_GATES = (
    ("G0", "DATA_INTEGRITY"), ("G1", "FRESHNESS"), ("G1U", "UNIT_PRICE_CONSISTENCY"),
    ("GV", "VOLATILITY"), ("GR", "MARKET_REGIME"), ("GD", "DIRECTION_EDGE"),
    ("G7", "NO_SEVERE_CONTRADICTION"), ("G3", "MULTI_TIMEFRAME_AGREEMENT"),
    ("G2", "CATALOG_SUPPORT"), ("GE", "ENTRY_QUALITY"), ("G4", "VALID_STOP"),
    ("G5", "MIN_RISK_REWARD"), ("GP", "ROOM_TO_TARGET"), ("G6S", "SPREAD"),
    ("GS", "RISK_PLAN_SIZING"), ("G6", "LIQUIDITY_DEPTH"), ("G8", "HORIZON_EXPIRY"),
)
_VOL_INDEX = {"LOW": 0, "NORMAL": 1, "HIGH": 2}


def _bars_problem(bars: Sequence[Bar]) -> str | None:
    prev: int | None = None
    for b in bars:
        vals = (b.o, b.h, b.l, b.c, b.v)
        if (not isinstance(b.ts, int) or isinstance(b.ts, bool)
                or not all(isinstance(x, Decimal) and x.is_finite() for x in vals)):
            return "BAR_NOT_INT_TS_OR_DECIMAL"
        if b.l <= 0 or b.h < b.l or not (b.l <= b.o <= b.h) or not (b.l <= b.c <= b.h) or b.v < 0:
            return "BAR_OHLC_INVALID"
        if b.ts % RES_15M:
            return "BAR_NOT_ALIGNED_TO_15M"
        if prev is not None and b.ts <= prev:
            return "BARS_NOT_STRICTLY_ASCENDING"
        prev = b.ts
    return None


def _external_view(ext: ExternalConfirmation) -> dict[str, Any]:
    return {"label": "EXTERNAL", "status": ext.status, "direction": ext.direction,
            "strength": ext.strength, "sources": list(ext.sources), "detail": [list(x) for x in ext.detail],
            "as_of_ms": ext.as_of_ms, "note": "CONFIRMATION_ONLY_NOT_NOBITEX_DATA"}


def build_scenario(cfg: RiskConfig, snap: MarketSnapshot, params: ScenarioParams | None = None
                   ) -> MarginScenario:
    """Pure function: Nobitex-native snapshot -> MarginScenario (paper only, never raises on bad data).

    LONG/SHORT is emitted only if every gate passes AND the risk plan could be sized from a verified
    fee and a fresh Nobitex book. Otherwise WAIT / NO_TRADE / INSUFFICIENT_DATA with no price levels.
    Entry, stop and targets come exclusively from Nobitex candles and book; external data may only veto.
    """
    p = params or ScenarioParams()
    sc = MarginScenario(symbol=snap.symbol, analysis_ts=snap.now_s)
    state: dict[str, tuple[str, str]] = {}
    dq: dict[str, Any] = {"price_source": "NOBITEX_NATIVE", "price_unit": "IRR", "external_label": "EXTERNAL"}

    def gates_list() -> list[dict[str, str]]:
        out = []
        for gid, name in _GATES:
            status, why = state.get(gid, ("NOT_EVALUATED", ""))
            out.append(_gate(gid, name, status, "BLOCKING", why))
        return out

    def ok(gid: str, why: str = "") -> None:
        state[gid] = ("PASS", why)

    def halt(gid: str, direction: str, reason: str) -> MarginScenario:
        state[gid] = ("FAIL", reason)
        sc.external = _external_view(snap.external)
        return _early(sc, gates_list(), direction, reason, dq)

    # ---- G0 integrity -------------------------------------------------------
    if not snap.lineage_verified:
        return halt("G0", "INSUFFICIENT_DATA", "LINEAGE_UNVERIFIED")
    raw = tuple(snap.bars_15m)
    if not raw:
        return halt("G0", "INSUFFICIENT_DATA", "NO_CANDLES")
    problem = _bars_problem(raw)
    if problem:
        return halt("G0", "INSUFFICIENT_DATA", problem)
    bars = mi.contiguous_tail(raw, RES_15M)
    dq.update({"bars_15m_total": len(raw), "bars_15m_contiguous": len(bars)})
    if len(bars) < p.min_bars_15m:
        return halt("G0", "INSUFFICIENT_DATA",
                    "CANDLE_GAPS_IN_RECENT_HISTORY" if len(raw) >= p.min_bars_15m else "TOO_FEW_BARS")
    ok("G0")

    # ---- G1 freshness (candles and Nobitex book) -----------------------------
    close_ts = bars[-1].ts + RES_15M
    candle_age = snap.now_s - close_ts
    dq.update({"last_bar_close_ts": close_ts, "candle_age_s": candle_age})
    if candle_age < 0:
        return halt("G1", "INSUFFICIENT_DATA", "CANDLE_NOT_COMPLETE_OR_IN_FUTURE")
    if candle_age > p.freshness_multiple * RES_15M:
        return halt("G1", "INSUFFICIENT_DATA", "CANDLES_STALE")
    try:
        bid_lv, ask_lv = normalize_book(snap.bids, snap.asks)
    except (TypeError, ValueError, IndexError):
        return halt("G1", "INSUFFICIENT_DATA", "BOOK_INVALID_NUMBERS")
    if not bid_lv or not ask_lv:
        return halt("G1", "INSUFFICIENT_DATA", "BOOK_MISSING")
    if bid_lv[0][0] >= ask_lv[0][0]:
        return halt("G1", "INSUFFICIENT_DATA", "BOOK_CROSSED")
    if snap.book_age_s is None:
        return halt("G1", "INSUFFICIENT_DATA", "BOOK_AGE_UNKNOWN")
    dq["book_age_s"] = snap.book_age_s
    if snap.book_age_s < 0 or snap.book_age_s > cfg.max_book_age_s:
        return halt("G1", "INSUFFICIENT_DATA", "BOOK_STALE")
    ok("G1")

    # ---- G1U unit / price consistency (candles vs Nobitex book) --------------
    best_bid, best_ask = bid_lv[0][0], ask_lv[0][0]
    mid = (best_bid + best_ask) / 2
    close = bars[-1].c
    ratio = close / mid
    if abs(ratio - 1) > p.max_price_divergence:
        tenfold = D("9") <= ratio <= D("11") or D("0.09") <= ratio <= D("0.11")
        return halt("G1U", "INSUFFICIENT_DATA",
                    "UNIT_MISMATCH_TOMAN_VS_IRR" if tenfold else "CANDLE_BOOK_PRICE_DIVERGENCE")
    ok("G1U")

    # ---- GV volatility / GR regime -------------------------------------------
    atr_series = mi.atr(bars, p.atr_period)
    a = mi.last(atr_series)
    if a is None or a <= 0:
        return halt("GV", "INSUFFICIENT_DATA", "ATR_UNAVAILABLE")
    vol = _vol_regime(bars, atr_series)
    if vol is None:
        return halt("GV", "INSUFFICIENT_DATA", "VOLATILITY_REGIME_UNAVAILABLE")
    sc.volatility_regime = vol
    if vol == "EXTREME":
        return halt("GV", "NO_TRADE", "EXTREME_VOLATILITY")
    ok("GV", vol)
    closes = [b.c for b in bars]
    er = mi.efficiency_ratio(closes, 20)
    if er is None:
        return halt("GR", "INSUFFICIENT_DATA", "REGIME_UNAVAILABLE")
    sc.regime = "TRENDING" if er >= p.er_trend_threshold else "RANGING"

    # ---- evidence -----------------------------------------------------------------
    t15 = _trend(bars, *p.trend_15m)
    h1, h4 = mi.resample(bars, RES_15M, RES_1H), mi.resample(bars, RES_15M, RES_4H)
    t1h, t4h = _trend(h1, *p.trend_1h), _trend(h4, *p.trend_4h)
    dq["timeframes"] = {"15m": len(bars), "1h": len(h1), "4h": len(h4),
                        "4h_status": "COMPUTED" if t4h else UNAVAILABLE}
    if t15 is None or t1h is None:
        return halt("GR", "INSUFFICIENT_DATA", "TREND_HISTORY_UNAVAILABLE_15M_OR_1H")
    ev: list[dict[str, Any]] = [
        _ev("TREND_15M", "15m", t15["trend"], D("1.0"), f"close={_s(t15['close'])} ema_slow={_s(t15['slow'])}"),
        _ev("TREND_1H", "1h", t1h["trend"], D("1.5"), f"close={_s(t1h['close'])} ema_slow={_s(t1h['slow'])}"),
    ]
    if t4h:
        ev.append(_ev("TREND_4H", "4h", t4h["trend"], D("2.0"), f"close={_s(t4h['close'])} ema_slow={_s(t4h['slow'])}"))
    pivots = mi.swings(bars, p.swing_k)
    struct = mi.structure(pivots)
    if struct:
        ev.append(_ev("STRUCTURE", "15m", {"UP": LONG, "DOWN": SHORT}.get(struct, "NEUTRAL"), D("1.0"), struct))
    hist = mi.last(mi.macd(closes)[2])
    if hist is not None:
        ev.append(_ev("MACD_HIST", "15m", LONG if hist > 0 else SHORT if hist < 0 else "NEUTRAL", D("0.5"), _s(hist, "0.01")))
    rsi14 = mi.last(mi.rsi(closes, 14))
    if rsi14 is not None:
        ev.append(_ev("RSI14", "15m", LONG if rsi14 > 55 else SHORT if rsi14 < 45 else "NEUTRAL", D("0.5"), _s(rsi14, "0.1")))
    vw = mi.vwap(bars, 48)
    if vw is not None:
        ev.append(_ev("VWAP48", "15m", LONG if close > vw else SHORT if close < vw else "NEUTRAL", D("0.5"), _s(vw)))
    udv = mi.up_down_volume_ratio(bars, 20)
    if udv is not None:
        ev.append(_ev("UP_DOWN_VOLUME", "15m", LONG if udv > D("1.2") else SHORT if udv < D("0.8333") else "NEUTRAL",
                      D("0.5"), format(udv, "f") if udv.is_finite() else "INF"))
    bd = band_depth(bid_lv, asks=False, band_bps=p.book_band_bps)
    ad = band_depth(ask_lv, asks=True, band_bps=p.book_band_bps)
    if bd + ad > 0:
        imb = (bd - ad) / (bd + ad)
        ev.append(_ev("BOOK_IMBALANCE", "book", LONG if imb > p.imbalance_threshold else
                      SHORT if imb < -p.imbalance_threshold else "NEUTRAL", D("0.5"), _s(imb, "0.01"), "NOBITEX_BOOK"))
    total_w = sum((e["weight"] for e in ev), D(0))
    sc.evidence = ev
    sc.long_score = sum((e["weight"] for e in ev if e["supports"] == LONG), D(0)) / total_w
    sc.short_score = sum((e["weight"] for e in ev if e["supports"] == SHORT), D(0)) / total_w

    if sc.regime != "TRENDING":
        return halt("GR", "WAIT", "RANGING_REGIME_NO_EDGE")
    ok("GR", f"ER={_s(er, '0.01')}")

    # ---- GD direction edge (external may only veto) --------------------------------
    ext = snap.external
    long_v: list[str] = []
    short_v: list[str] = []
    ext_ok = (ext.status != UNAVAILABLE and ext.direction in (LONG, SHORT)
              and ext.strength is not None and D(0) <= ext.strength <= D(1))
    if ext_ok and ext.strength >= p.external_veto_strength:
        (long_v if ext.direction == SHORT else short_v).append("EXTERNAL_CONTRADICTION")
    if ext.status != UNAVAILABLE and not ext_ok:
        sc.notes.append("EXTERNAL_INPUT_INVALID_IGNORED")
    sc.notes.append("TICK_SIZE_UNVERIFIED")
    dec = select_direction(cfg, sc.long_score, sc.short_score, long_vetoes=long_v, short_vetoes=short_v)
    if dec.direction is None:
        return halt("GD", "WAIT", dec.reason)
    side = dec.direction
    ok("GD", dec.reason)

    # ---- G7 contradiction, G3 multi-timeframe --------------------------------------
    opposite = SHORT if side == LONG else LONG
    other_score = sc.short_score if side == LONG else sc.long_score
    if other_score > p.max_opposing_share:
        return halt("G7", "WAIT", "SEVERE_CONTRADICTION_AMONG_EVIDENCE")
    ok("G7")
    if t15["trend"] != side or t1h["trend"] != side:
        return halt("G3", "WAIT", f"MTF_DISAGREEMENT:15m={t15['trend']},1h={t1h['trend']}")
    if t4h and t4h["trend"] == opposite:
        return halt("G3", "WAIT", "HTF_4H_OPPOSES")
    ok("G3", "4H_CONFIRMED" if t4h else "4H_UNAVAILABLE_NOT_USED")

    # ---- G2 catalog support --------------------------------------------------------
    cat = snap.catalog
    if cat.age_s is None or cat.age_s < 0 or cat.age_s > p.max_catalog_age_s:
        return halt("G2", "INSUFFICIENT_DATA", "CATALOG_STALE_OR_UNKNOWN")
    enabled = cat.buy_enabled if side == LONG else cat.sell_enabled
    if enabled is None:
        return halt("G2", "INSUFFICIENT_DATA", "DIRECTION_SUPPORT_UNKNOWN")
    if enabled is False:
        return halt("G2", "NO_TRADE", "DIRECTION_NOT_ENABLED_ON_NOBITEX")
    ok("G2", f"basis={cat.timestamp_basis}")

    # ---- GE entry quality ------------------------------------------------------------
    ema_fast = mi.last(mi.ema(closes, p.trend_15m[0]))
    extension = abs(close - ema_fast) / a
    grade = "A" if extension <= D("0.5") else "B" if extension <= D("1.0") else "C"
    sc.entry_quality = {"grade": grade, "extension_atr": extension, "ema_fast": ema_fast, "label": "COMPUTED"}
    if _GRADES[grade] < _GRADES[p.min_entry_grade]:
        return halt("GE", "WAIT", "ENTRY_OVEREXTENDED_WAIT_FOR_PULLBACK")
    ok("GE", grade)

    # ---- G4 stop, G5 R/R, GP room (all from Nobitex data) -----------------------------
    entry = best_ask if side == LONG else best_bid
    leg = _last_leg(pivots, side)
    if leg is None:
        return halt("G4", "INSUFFICIENT_DATA", "NO_STRUCTURE_FOR_STOP")
    floor = p.stop_floor_atr[_VOL_INDEX[vol]] * a
    if side == LONG:
        stop = min(leg[0].price - p.stop_buffer_atr * a, entry - floor)
    else:
        stop = max(leg[0].price + p.stop_buffer_atr * a, entry + floor)
    dist, tps = _exact_levels(side, entry, stop, p.tp_multiples)
    if dist > p.max_stop_atr * a:
        return halt("G4", "NO_TRADE", "STOP_TOO_WIDE")
    if dist < p.min_stop_atr * a or stop <= 0:
        return halt("G4", "NO_TRADE", "STOP_TOO_TIGHT_OR_INVALID")
    ok("G4", f"dist_atr={_s(dist / a, '0.01')}")
    gross = list(p.tp_multiples)
    if gross[0] < p.min_rr_tp1:
        return halt("G5", "WAIT", "RISK_REWARD_BELOW_MINIMUM")
    ok("G5")
    barrier = [s.price for s in pivots if (s.kind == "H" and s.price > entry)] if side == LONG else \
              [s.price for s in pivots if (s.kind == "L" and s.price < entry)]
    if barrier:
        nearest = min(barrier) if side == LONG else max(barrier)
        if abs(nearest - entry) / dist < p.min_room_r:
            return halt("GP", "WAIT", "NO_ROOM_TO_TARGET")
    ok("GP")

    # ---- G6S spread, GS sizing, G6 depth -----------------------------------------------
    spread_bps = (best_ask - best_bid) / mid * D(10000)
    dq["spread_bps"] = spread_bps
    if spread_bps > p.max_spread_bps:
        return halt("G6S", "WAIT", "SPREAD_TOO_WIDE")
    ok("G6S")
    cat_fresh = "REAL"        # catalog age already validated above; basis is client receipt time
    plan = compute_risk_plan(
        cfg, side=side, entry=entry, stop=stop, targets=tps, price_unit="IRR", entry_order_type="MARKET",
        bids=snap.bids, asks=snap.asks, book_age_s=snap.book_age_s,
        exchange_max_leverage=cat.max_leverage, exchange_leverage_status=cat_fresh if cat.max_leverage else UNAVAILABLE)
    if plan.status == UNAVAILABLE:
        sc.risk_plan = {"status": plan.status, "unavailable": plan.unavailable, "notes": plan.notes,
                        "mode": plan.mode, "dry_run": plan.dry_run, "live_trading_enabled": plan.live_trading_enabled}
        why = ",".join(f"{u['component']}:{u['reason']}" for u in plan.unavailable) or "UNKNOWN"
        return halt("GS", "INSUFFICIENT_DATA", f"SIZING_UNAVAILABLE:{why}")
    ok("GS", plan.status)
    risk_only_qty = cfg.risk_budget_irr / dist
    share = (plan.qty_risk_only or D(0)) / risk_only_qty
    dq["liquidity_share"] = share
    if share < p.min_liquidity_share:
        return halt("G6", "WAIT", "LIQUIDITY_LIMITS_SIZE")
    ok("G6")

    # ---- G8 horizon / expiry, then publish ---------------------------------------------
    expires = close_ts + p.max_holding_bars * RES_15M
    ok("G8")
    sc.direction, sc.reason = side, "ALL_GATES_PASSED"
    sc.gates, sc.data_quality, sc.external = gates_list(), dq, _external_view(ext)
    sc.analysis_bar_close_ts = close_ts
    sc.entry, sc.entry_order_type, sc.stop_loss, sc.take_profits, sc.gross_rr = entry, "MARKET", stop, tps, gross
    sc.entry_zone = (min(entry, ema_fast), max(entry, ema_fast))
    sc.holding_period, sc.expires_at, sc.max_holding_bars = (
        f"UP_TO_{p.max_holding_bars * 15}_MINUTES", expires, p.max_holding_bars)
    sc.invalidation = [f"15M_CLOSE_{'BELOW' if side == LONG else 'ABOVE'}_{format(stop, 'f')}",
                       f"1H_TREND_TURNS_{opposite}", "EXTERNAL_STRONGLY_CONTRADICTS", f"EXPIRES_AT_{expires}"]
    sc.invalidation_rules = {"stop_loss": stop, "opposite_1h_trend": opposite, "expires_at": expires,
                             "external_veto_strength": p.external_veto_strength}
    sc.risk_plan = plan.to_dict()
    canon = lambda x: format(x.normalize(), "f")      # 1061249 and 1061249.0 are the same signal
    sc.signal_id = hashlib.sha256(
        f"{snap.symbol}|{side}|{close_ts}|{canon(entry)}|{canon(stop)}".encode()).hexdigest()[:16]
    return sc
