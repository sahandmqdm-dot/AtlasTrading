"""Tests for the paper-only Margin scenario engine (atlas.analysis.margin_scenario).

All market data is synthetic and deterministic (no DB, no network). Prices are IRR.
"""
from __future__ import annotations

import dataclasses
import json
import math
from dataclasses import replace
from decimal import Decimal as D

import pytest

from atlas.analysis import margin_indicators as mi
from atlas.analysis import margin_scenario as ms
from atlas.analysis.margin_indicators import Bar
from atlas.analysis.margin_risk import RiskConfig, to_irr
from atlas.analysis.margin_scenario import (
    CatalogInfo, ExternalConfirmation, MarginScenario, MarketSnapshot, ScenarioParams, build_scenario,
)

START = 14400 * 125000
CFG = RiskConfig(fee_rate_per_side=D("0.0005"), leverage_selected=D("3"))
GATE_IDS = [gid for gid, _ in ms._GATES]


# ------------------------------------------------------------------ builders ---
def gen(n=200, base=1_000_000, slope=300, amp=1500, period=24, w=3500, phase=0, sign=1):
    bars, prev = [], D(base)
    for i in range(n):
        c = D(int(round(base + sign * slope * i + amp * math.sin(2 * math.pi * (i + phase) / period))))
        o = prev
        h = max(o, c) + w + (i * 37 % 11) * 40          # varying wicks => strict pivots, like real candles
        l = min(o, c) - w - (i * 53 % 13) * 35
        bars.append(Bar(START + 900 * i, o, h, l, c, D(100 + i % 7)))
        prev = c
    return tuple(bars)


def reversal(n_drop, step, w=3500):
    out = list(gen(w=w))[:200 - n_drop]
    prev = out[-1].c
    for i in range(n_drop):
        c, o = prev - D(step), prev
        out.append(Bar(out[-1].ts + 900, o, max(o, c) + D(w + i * 37 % 11 * 40), min(o, c) - D(w + i * 53 % 13 * 35), c, D(120)))
        prev = c
    return tuple(out)


LONG_BARS = gen(phase=0, slope=300, amp=1500, w=3500, sign=1)
SHORT_BARS = gen(phase=0, slope=600, amp=2500, w=5000, sign=-1)
CATALOG = CatalogInfo(max_leverage=D("5"), buy_enabled=True, sell_enabled=True, age_s=60,
                      timestamp_basis="CLIENT_RECEIPT_ONLY")


def snap(bars=LONG_BARS, *, spread=200, depth=100000, book_age=5, catalog=CATALOG, external=None,
         lineage=True, now_extra=60, bids=None, asks=None, symbol="BTCIRT"):
    last = D(str(bars[-1].c))
    bid, ask = last - D(spread) // 2, last + D(spread) // 2
    return MarketSnapshot(
        symbol=symbol, now_s=bars[-1].ts + 900 + now_extra, bars_15m=bars, lineage_verified=lineage,
        bids=((bid, D(depth)), (bid - 1000, D(depth))) if bids is None else bids,
        asks=((ask, D(depth)), (ask + 1000, D(depth))) if asks is None else asks,
        book_age_s=None if book_age is None else D(book_age), catalog=catalog,
        external=external or ExternalConfirmation())


def gate_status(sc):
    return {g["id"]: g["status"] for g in sc.gates}


def assert_no_levels(sc):
    assert sc.entry is None and sc.stop_loss is None and sc.entry_zone is None
    assert sc.take_profits == [] and sc.gross_rr == []
    assert sc.expires_at is None and sc.signal_id is None and sc.holding_period is None
    assert "NO_PRICE_LEVELS_WITHOUT_VALID_DATA" in sc.notes
    assert sc.risk_plan is None or ("position_qty" not in sc.risk_plan and "entry" not in sc.risk_plan)


def assert_safety(sc):
    assert (sc.mode, sc.dry_run, sc.live_trading_enabled) == ("PAPER_ONLY", True, False)
    assert sc.exchange == "Nobitex" and sc.market_type == "MARGIN"
    assert sc.confidence == "UNAVAILABLE" and sc.confidence_reason == "NO_STATISTICAL_CALIBRATION"


def blocked(sc, direction, reason_prefix, failed_gate):
    assert sc.direction == direction, (sc.direction, sc.reason)
    assert sc.reason.startswith(reason_prefix), sc.reason
    st = gate_status(sc)
    idx = GATE_IDS.index(failed_gate)
    assert st[failed_gate] == "FAIL"
    assert all(st[g] == "PASS" for g in GATE_IDS[:idx])
    assert all(st[g] == "NOT_EVALUATED" for g in GATE_IDS[idx + 1:])
    assert_no_levels(sc)
    assert_safety(sc)


def no_floats(obj):
    if isinstance(obj, float):
        return False
    if isinstance(obj, dict):
        return all(no_floats(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return all(no_floats(v) for v in obj)
    return True


# --------------------------------------------------------- LONG / SHORT pass ---
def test_long_scenario_passes_every_gate_with_nobitex_native_levels():
    sc = build_scenario(CFG, snap())
    assert (sc.direction, sc.reason) == ("LONG", "ALL_GATES_PASSED")
    assert all(g["status"] == "PASS" for g in sc.gates) and len(sc.gates) == len(ms._GATES)
    best_ask = LONG_BARS[-1].c + D(100)
    assert sc.entry == best_ask and sc.entry_order_type == "MARKET"
    assert sc.stop_loss < sc.entry < sc.take_profits[0] < sc.take_profits[1] < sc.take_profits[2]
    assert sc.gross_rr == [D("1.5"), D("2.5"), D("4.0")]
    assert sc.entry_zone[0] <= sc.entry <= sc.entry_zone[1]
    assert sc.entry_quality["grade"] in ("A", "B")
    assert sc.regime == "TRENDING" and sc.volatility_regime in ("LOW", "NORMAL", "HIGH")
    assert sc.long_score > sc.short_score and len(sc.signal_id) == 16
    assert sc.evidence_for() and all(e["supports"] == "LONG" for e in sc.evidence_for())
    assert_safety(sc)


@pytest.mark.parametrize("side,bars", [("LONG", LONG_BARS), ("SHORT", SHORT_BARS)])
def test_targets_are_exact_multiples_of_the_risk_distance(side, bars):
    from decimal import localcontext
    sc = build_scenario(CFG, snap(bars))
    assert sc.direction == side, (sc.direction, sc.reason)
    sign = 1 if side == "LONG" else -1
    with localcontext() as ctx:                       # recompute R from the published prices, exactly
        ctx.prec = 60
        dist = abs(sc.entry - sc.stop_loss)
        recomputed = [sign * (tp - sc.entry) / dist for tp in sc.take_profits]
    assert recomputed == sc.gross_rr


def test_short_scenario_is_the_mirror_image():
    sc = build_scenario(CFG, snap(SHORT_BARS))
    assert (sc.direction, sc.reason) == ("SHORT", "ALL_GATES_PASSED")
    best_bid = SHORT_BARS[-1].c - D(100)
    assert sc.entry == best_bid
    assert sc.take_profits[2] < sc.take_profits[1] < sc.take_profits[0] < sc.entry < sc.stop_loss
    assert sc.short_score > sc.long_score
    assert any(e["supports"] == "LONG" for e in sc.evidence_against())      # a real opposing indicator is reported
    assert_safety(sc)


@pytest.mark.parametrize("bars", [LONG_BARS, SHORT_BARS])
def test_passing_scenario_risk_plan_respects_budget_and_units(bars):
    sc = build_scenario(CFG, snap(bars))
    plan = sc.risk_plan
    assert plan["status"] == "OK" and plan["mode"] == "PAPER_ONLY" and plan["live_trading_enabled"] is False
    assert plan["paper_capital_irr"] == "50000000" and plan["risk_budget_irr"] == "500000"   # 5,000,000 / 50,000 TOMAN x10
    assert D("0") < D(plan["max_loss_at_stop_irr"]) <= D("500000")
    assert D(plan["fees_at_stop_irr"]) > 0 and plan["slippage_basis"] == "BOOK_ESTIMATE"
    assert plan["leverage_limit"] == "3" and D(plan["position_qty"]) > 0
    assert plan["liquidation_distance"] == "UNAVAILABLE" and plan["margin_holding_cost"] == "UNAVAILABLE"
    assert [t["label"] for t in plan["targets"]] == ["TP1", "TP2", "TP3"]


def test_expiry_invalidation_and_signal_id_are_defined_and_deterministic():
    a, b = build_scenario(CFG, snap()), build_scenario(CFG, snap())
    assert a.to_dict() == b.to_dict() and a.signal_id == b.signal_id
    close_ts = LONG_BARS[-1].ts + 900
    assert a.analysis_bar_close_ts == close_ts and a.expires_at == close_ts + 96 * 900
    assert a.holding_period == "UP_TO_1440_MINUTES" and a.max_holding_bars == 96
    assert any(x.startswith("15M_CLOSE_BELOW_") for x in a.invalidation) and "1H_TREND_TURNS_SHORT" in a.invalidation
    assert a.invalidation_rules["stop_loss"] == a.stop_loss
    assert build_scenario(CFG, snap(symbol="ETHIRT")).signal_id != a.signal_id


# ------------------------------------------------------------ missing/stale/etc ---
def test_lineage_unverified_blocks_everything():
    blocked(build_scenario(CFG, snap(lineage=False)), "INSUFFICIENT_DATA", "LINEAGE_UNVERIFIED", "G0")


def test_no_candles_and_too_few_candles():
    blocked(build_scenario(CFG, replace(snap(), bars_15m=())), "INSUFFICIENT_DATA", "NO_CANDLES", "G0")
    blocked(build_scenario(CFG, snap(LONG_BARS[-50:])), "INSUFFICIENT_DATA", "TOO_FEW_BARS", "G0")


def test_gap_in_recent_candles_is_incomplete_data():
    gapped = LONG_BARS[:-10] + LONG_BARS[-9:]           # one 15m bar missing 10 bars ago
    blocked(build_scenario(CFG, snap(gapped)), "INSUFFICIENT_DATA", "CANDLE_GAPS_IN_RECENT_HISTORY", "G0")


def test_gap_in_old_history_does_not_block_when_recent_tail_is_long_enough():
    sc = build_scenario(CFG, snap(LONG_BARS[:10] + LONG_BARS[11:]))
    assert sc.data_quality["bars_15m_total"] == 199 and sc.data_quality["bars_15m_contiguous"] == 189
    assert sc.direction in ("LONG", "WAIT", "NO_TRADE", "INSUFFICIENT_DATA")      # engine ran on the clean tail


def _mutate_last(**kw):
    return LONG_BARS[:-1] + (replace(LONG_BARS[-1], **kw),)


@pytest.mark.parametrize("bars,reason", [
    (LONG_BARS + (LONG_BARS[-1],), "BARS_NOT_STRICTLY_ASCENDING"),
    (tuple(reversed(LONG_BARS)), "BARS_NOT_STRICTLY_ASCENDING"),
    (_mutate_last(ts=LONG_BARS[-1].ts + 1), "BAR_NOT_ALIGNED_TO_15M"),
    (_mutate_last(h=D(1), l=D(2)), "BAR_OHLC_INVALID"),
    (_mutate_last(c=D(0), l=D(0)), "BAR_OHLC_INVALID"),
    (_mutate_last(v=D(-1)), "BAR_OHLC_INVALID"),
    (_mutate_last(c=1062298.5), "BAR_NOT_INT_TS_OR_DECIMAL"),          # float price rejected
    (_mutate_last(c=D("NaN")), "BAR_NOT_INT_TS_OR_DECIMAL"),
    (_mutate_last(ts=float(LONG_BARS[-1].ts)), "BAR_NOT_INT_TS_OR_DECIMAL"),
])
def test_corrupt_candles_are_rejected(bars, reason):
    blocked(build_scenario(CFG, snap(bars)), "INSUFFICIENT_DATA", reason, "G0")


def test_stale_and_future_candles():
    blocked(build_scenario(CFG, snap(now_extra=1801)), "INSUFFICIENT_DATA", "CANDLES_STALE", "G1")
    assert build_scenario(CFG, snap(now_extra=1800)).direction == "LONG"                 # boundary is inclusive
    blocked(build_scenario(CFG, snap(now_extra=-1)), "INSUFFICIENT_DATA", "CANDLE_NOT_COMPLETE_OR_IN_FUTURE", "G1")


@pytest.mark.parametrize("kwargs,reason", [
    ({"bids": (), "asks": ()}, "BOOK_MISSING"),
    ({"bids": ((D(1_061_000), D(0)),)}, "BOOK_MISSING"),                                   # zero-size levels are not liquidity
    ({"bids": ((D(1_070_000), D(10)),)}, "BOOK_CROSSED"),
    ({"book_age": None}, "BOOK_AGE_UNKNOWN"),
    ({"book_age": 121}, "BOOK_STALE"),
    ({"book_age": -1}, "BOOK_STALE"),
    ({"bids": ((1061000.5, D(10)),)}, "BOOK_INVALID_NUMBERS"),                             # float price
    ({"asks": ((D(1_061_300), 5.5),)}, "BOOK_INVALID_NUMBERS"),                            # float quantity
])
def test_invalid_stale_or_missing_order_book(kwargs, reason):
    blocked(build_scenario(CFG, snap(**kwargs)), "INSUFFICIENT_DATA", reason, "G1")


def test_book_age_boundary_is_inclusive():
    assert build_scenario(CFG, snap(book_age=120)).direction == "LONG"


# ------------------------------------------------------- TOMAN / IRR units ---
def _scaled(bars, factor):
    return tuple(Bar(b.ts, b.o * factor, b.h * factor, b.l * factor, b.c * factor, b.v) for b in bars)


def _book_scaled(factor):
    s = snap()
    return {"bids": tuple((p * factor, q) for p, q in s.bids), "asks": tuple((p * factor, q) for p, q in s.asks)}


def test_candles_in_toman_against_irr_book_are_rejected_not_rescaled():
    toman = _scaled(LONG_BARS, D("0.1"))
    blocked(build_scenario(CFG, snap(toman, **{k: snap().bids if k == "bids" else snap().asks for k in ("bids", "asks")})),
            "INSUFFICIENT_DATA", "UNIT_MISMATCH_TOMAN_VS_IRR", "G1U")


def test_book_in_toman_against_irr_candles_is_rejected():
    blocked(build_scenario(CFG, snap(**_book_scaled(D("0.1")))), "INSUFFICIENT_DATA",
            "UNIT_MISMATCH_TOMAN_VS_IRR", "G1U")


def test_moderate_candle_book_divergence_is_contradictory_data():
    blocked(build_scenario(CFG, snap(**_book_scaled(D("1.2")))), "INSUFFICIENT_DATA",
            "CANDLE_BOOK_PRICE_DIVERGENCE", "G1U")


def test_toman_candles_explicitly_converted_with_to_irr_match_native_irr_result():
    toman_bars = tuple(Bar(b.ts, b.o / 10, b.h / 10, b.l / 10, b.c / 10, b.v) for b in LONG_BARS)
    converted = tuple(Bar(b.ts, *(to_irr(x, "TOMAN") for x in (b.o, b.h, b.l, b.c)), b.v) for b in toman_bars)
    assert converted == LONG_BARS
    a, b = build_scenario(CFG, snap(converted)), build_scenario(CFG, snap())
    assert (a.direction, a.entry, a.stop_loss, a.take_profits) == (b.direction, b.entry, b.stop_loss, b.take_profits)
    assert a.signal_id == b.signal_id                      # Decimal('1061249.0') vs Decimal('1061249') is one signal
    assert a.risk_plan["position_qty"] == b.risk_plan["position_qty"]


def test_toman_denominated_budget_never_leaks_into_irr_sizing():
    sc = build_scenario(CFG, snap())
    assert D(sc.risk_plan["risk_budget_irr"]) == D("50000") * 10 == to_irr(D("50000"), "TOMAN")
    assert D(sc.risk_plan["paper_capital_irr"]) == to_irr(D("5000000"), "TOMAN")
    # a mistakenly 10x-too-small budget (old bug) would size 10x smaller; prove the engine reflects the config
    small = build_scenario(replace(CFG, paper_capital_irr=D("5000000")), snap())
    assert D(small.risk_plan["position_qty"]) * 10 < D(sc.risk_plan["position_qty"]) * D("1.05")
    assert D(small.risk_plan["max_loss_at_stop_irr"]) <= D("50000")


# --------------------------------------------------------------- failing gates ---
GATE_CASES = [
    ("ranging", dict(phase=13, slope=300, amp=3500, w=2500, sign=1), "WAIT", "RANGING_REGIME_NO_EDGE", "GR"),
    ("extreme_vol", dict(phase=1, slope=900, amp=1500, w=5000, sign=-1), "NO_TRADE", "EXTREME_VOLATILITY", "GV"),
    ("overextended", dict(phase=0, slope=600, amp=1500, w=2500, sign=1), "WAIT", "ENTRY_OVEREXTENDED_WAIT_FOR_PULLBACK", "GE"),
    ("stop_too_wide", dict(phase=0, slope=300, amp=1500, w=2500, sign=1), "NO_TRADE", "STOP_TOO_WIDE", "G4"),
    ("no_structure", dict(phase=0, slope=600, amp=1500, w=3500, sign=1), "INSUFFICIENT_DATA", "NO_STRUCTURE_FOR_STOP", "G4"),
    ("no_room", dict(phase=2, slope=300, amp=2500, w=2500, sign=1), "WAIT", "NO_ROOM_TO_TARGET", "GP"),
]


@pytest.mark.parametrize("name,kw,direction,reason,gate", GATE_CASES, ids=[c[0] for c in GATE_CASES])
def test_each_failed_required_gate_withholds_signal_and_levels(name, kw, direction, reason, gate):
    blocked(build_scenario(CFG, snap(gen(**kw))), direction, reason, gate)


def test_ranging_regime_is_wait_even_if_some_evidence_points_one_way():
    sc = build_scenario(CFG, snap(gen(**GATE_CASES[0][1])))
    assert sc.regime == "RANGING" and sc.evidence and sc.long_score is not None        # evidence kept, levels not


def test_weak_edge_waits_instead_of_forcing_a_direction():
    strict = replace(CFG, min_winning_score=D("0.9"))
    blocked(build_scenario(strict, snap()), "WAIT", "NO_VALID_EDGE:SCORE_BELOW_MINIMUM", "GD")
    wide = replace(CFG, min_evidence_edge=D("0.9"))
    blocked(build_scenario(wide, snap()), "WAIT", "NO_VALID_EDGE:MARGIN_BELOW_MINIMUM", "GD")


def test_severe_contradiction_among_evidence_waits():
    blocked(build_scenario(CFG, snap(SHORT_BARS), ScenarioParams(max_opposing_share=D("0.05"))),
            "WAIT", "SEVERE_CONTRADICTION_AMONG_EVIDENCE", "G7")
    assert build_scenario(CFG, snap(SHORT_BARS)).direction == "SHORT"                  # same data, default threshold


RELAXED_CFG = replace(CFG, min_winning_score=D("0.4"), min_evidence_edge=D("0.05"))
RELAXED = ScenarioParams(max_opposing_share=D("1"), trend_15m=(3, 8))


def test_multi_timeframe_disagreement_waits():
    sc = build_scenario(RELAXED_CFG, snap(reversal(3, 1000)), RELAXED)
    blocked(sc, "WAIT", "MTF_DISAGREEMENT:15m=SHORT,1h=LONG", "G3")


def test_4h_opposition_waits():
    blocked(build_scenario(RELAXED_CFG, snap(reversal(16, 700)), RELAXED), "WAIT", "HTF_4H_OPPOSES", "G3")


def test_missing_4h_history_is_marked_unavailable_and_not_invented():
    sc = build_scenario(CFG, snap(), ScenarioParams(trend_4h=(3, 50)))
    assert sc.direction == "LONG" and sc.data_quality["timeframes"]["4h_status"] == "UNAVAILABLE"
    assert dict((g["id"], g["reason"]) for g in sc.gates)["G3"] == "4H_UNAVAILABLE_NOT_USED"
    assert all(e["id"] != "TREND_4H" for e in sc.evidence)


def test_missing_1h_history_is_insufficient_data():
    blocked(build_scenario(CFG, snap(), ScenarioParams(trend_1h=(5, 400))), "INSUFFICIENT_DATA",
            "TREND_HISTORY_UNAVAILABLE_15M_OR_1H", "GR")


def test_min_risk_reward_gate():
    blocked(build_scenario(CFG, snap(), ScenarioParams(min_rr_tp1=D("2"))), "WAIT", "RISK_REWARD_BELOW_MINIMUM", "G5")


def test_wide_spread_waits():
    blocked(build_scenario(CFG, snap(), ScenarioParams(max_spread_bps=D("1"))), "WAIT", "SPREAD_TOO_WIDE", "G6S")


def test_thin_order_book_limits_size_and_waits():
    thin = snap(depth=D("0.001"))
    blocked(build_scenario(CFG, thin), "WAIT", "LIQUIDITY_LIMITS_SIZE", "G6")


# ------------------------------------------------------------ catalog support ---
@pytest.mark.parametrize("catalog,direction,reason", [
    (replace(CATALOG, age_s=86401), "INSUFFICIENT_DATA", "CATALOG_STALE_OR_UNKNOWN"),
    (replace(CATALOG, age_s=None), "INSUFFICIENT_DATA", "CATALOG_STALE_OR_UNKNOWN"),
    (replace(CATALOG, age_s=-5), "INSUFFICIENT_DATA", "CATALOG_STALE_OR_UNKNOWN"),
    (replace(CATALOG, buy_enabled=None), "INSUFFICIENT_DATA", "DIRECTION_SUPPORT_UNKNOWN"),
    (replace(CATALOG, buy_enabled=False), "NO_TRADE", "DIRECTION_NOT_ENABLED_ON_NOBITEX"),
])
def test_long_requires_fresh_enabled_catalog(catalog, direction, reason):
    blocked(build_scenario(CFG, snap(catalog=catalog)), direction, reason, "G2")


def test_catalog_flags_are_direction_specific():
    assert build_scenario(CFG, snap(SHORT_BARS, catalog=replace(CATALOG, buy_enabled=False))).direction == "SHORT"
    blocked(build_scenario(CFG, snap(SHORT_BARS, catalog=replace(CATALOG, sell_enabled=False))),
            "NO_TRADE", "DIRECTION_NOT_ENABLED_ON_NOBITEX", "G2")
    assert build_scenario(CFG, snap(catalog=replace(CATALOG, sell_enabled=False))).direction == "LONG"


# ------------------------------------------ fees, slippage and position sizing ---
def test_missing_fee_rate_blocks_sizing_and_signal():
    sc = build_scenario(replace(CFG, fee_rate_per_side=None), snap())
    blocked(sc, "INSUFFICIENT_DATA", "SIZING_UNAVAILABLE:", "GS")
    assert "FEE_RATE:NO_VERIFIED_FEE_RATE_CONFIGURED" in sc.reason
    assert sc.risk_plan["status"] == "UNAVAILABLE" and "position_qty" not in sc.risk_plan


def test_unknown_leverage_blocks_sizing():
    sc = build_scenario(replace(CFG, leverage_selected=None), snap(catalog=replace(CATALOG, max_leverage=None)))
    blocked(sc, "INSUFFICIENT_DATA", "SIZING_UNAVAILABLE:", "GS")
    assert "MARGIN_LEVERAGE" in sc.reason


def test_slippage_cannot_be_estimated_without_a_fresh_book_so_no_size_is_shown():
    for kw in ({"book_age": None}, {"book_age": 500}, {"bids": (), "asks": ()}):
        sc = build_scenario(CFG, snap(**kw))
        assert sc.direction == "INSUFFICIENT_DATA" and sc.risk_plan is None
        assert_no_levels(sc)


def test_exchange_catalog_leverage_is_only_a_cap_not_a_size_driver():
    low = build_scenario(replace(CFG, leverage_selected=D("2")), snap())
    high = build_scenario(replace(CFG, leverage_selected=D("5")), snap())
    assert low.risk_plan["position_qty"] == high.risk_plan["position_qty"]
    assert low.risk_plan["max_loss_at_stop_irr"] == high.risk_plan["max_loss_at_stop_irr"]


# --------------------------------------------- Nobitex-native vs EXTERNAL data ---
def ext(direction, strength, status="CONTRADICTED", detail=()):
    return ExternalConfirmation(status=status, direction=direction, strength=strength,
                                sources=("OKX", "Bybit"), detail=detail, as_of_ms=1)


def test_external_confirmation_has_no_price_fields_by_construction():
    names = {f.name for f in dataclasses.fields(ExternalConfirmation)}
    assert names == {"status", "direction", "strength", "sources", "detail", "as_of_ms"}


def test_external_output_is_labelled_and_never_mixed_into_native_evidence():
    sc = build_scenario(CFG, snap(external=ext("LONG", D("0.9"), "CONFIRMED")))
    assert sc.external["label"] == "EXTERNAL" and sc.external["note"] == "CONFIRMATION_ONLY_NOT_NOBITEX_DATA"
    assert sc.external["sources"] == ["OKX", "Bybit"]
    assert {e["label"] for e in sc.evidence} <= {"COMPUTED", "NOBITEX_BOOK"}
    assert sc.data_quality["price_source"] == "NOBITEX_NATIVE" and sc.data_quality["external_label"] == "EXTERNAL"


def test_external_data_cannot_change_scores_levels_or_sizing():
    base = build_scenario(CFG, snap())
    for e in (ext("LONG", D("0.95"), "CONFIRMED"), ext("LONG", D("0.1"), "NEUTRAL"), ExternalConfirmation()):
        sc = build_scenario(CFG, snap(external=e))
        assert sc.direction == "LONG"
        assert (sc.entry, sc.stop_loss, sc.take_profits) == (base.entry, base.stop_loss, base.take_profits)
        assert sc.long_score == base.long_score and sc.risk_plan == base.risk_plan


def test_external_exchange_price_is_never_used_as_nobitex_entry():
    poisoned = ext("LONG", D("0.9"), "CONFIRMED", detail=(("last_price", "7718293645501"), ("mark_price", "1"),
                                                           ("entry", "5539182736401")))
    sc = build_scenario(CFG, snap(external=poisoned))
    assert sc.entry == LONG_BARS[-1].c + D(100)                       # Nobitex best ask only
    blob = json.dumps({k: v for k, v in sc.to_dict().items() if k != "external"})
    assert "7718293645501" not in blob and "5539182736401" not in blob
    assert sc.external["detail"] and ["last_price", "7718293645501"] in sc.external["detail"]   # shown only as EXTERNAL context


def test_strong_external_contradiction_vetoes_but_never_creates_a_direction():
    vetoed = build_scenario(CFG, snap(external=ext("SHORT", D("0.8"))))
    blocked(vetoed, "WAIT", "VETOED:EXTERNAL_CONTRADICTION", "GD")
    # an external SHORT signal cannot turn a Nobitex LONG into a SHORT, and weak contradiction does not veto
    assert build_scenario(CFG, snap(external=ext("SHORT", D("0.59")))).direction == "LONG"
    assert build_scenario(CFG, snap(external=ext("SHORT", D("0.6")))).direction == "WAIT"
    # external agreeing with a SHORT does not veto a SHORT
    assert build_scenario(CFG, snap(SHORT_BARS, external=ext("SHORT", D("0.9"), "CONFIRMED"))).direction == "SHORT"
    assert build_scenario(CFG, snap(SHORT_BARS, external=ext("LONG", D("0.9")))).direction == "WAIT"


def test_external_unavailable_or_invalid_is_ignored_with_a_note_and_not_trusted():
    assert build_scenario(CFG, snap(external=ExternalConfirmation())).external["status"] == "UNAVAILABLE"
    bad = build_scenario(CFG, snap(external=ext("SHORT", D("1.5"))))
    assert bad.direction == "LONG" and "EXTERNAL_INPUT_INVALID_IGNORED" in bad.notes
    nodir = build_scenario(CFG, snap(external=ext(None, D("0.9"))))
    assert nodir.direction == "LONG" and "EXTERNAL_INPUT_INVALID_IGNORED" in nodir.notes


def test_external_context_is_present_even_when_blocked_by_native_data():
    sc = build_scenario(CFG, snap(book_age=999, external=ext("LONG", D("0.9"), "CONFIRMED")))
    assert sc.direction == "INSUFFICIENT_DATA" and sc.external["label"] == "EXTERNAL"
    assert_no_levels(sc)


# --------------------------------------------------- Decimal / serialisation ---
@pytest.mark.parametrize("bars", [LONG_BARS, SHORT_BARS])
def test_levels_are_decimal_and_output_has_no_floats(bars):
    sc = build_scenario(CFG, snap(bars))
    assert all(isinstance(x, D) for x in (sc.entry, sc.stop_loss, *sc.take_profits, *sc.gross_rr,
                                          sc.long_score, sc.short_score, *sc.entry_zone))
    assert all(isinstance(e["weight"], D) for e in sc.evidence)
    out = sc.to_dict()
    assert no_floats(out) and isinstance(out["entry"], str)
    json.dumps(out)                                                   # fully serialisable
    assert out["evidence_for"] and out["mode"] == "PAPER_ONLY"


def test_safety_flags_hold_in_every_outcome():
    cases = [snap(), snap(SHORT_BARS), snap(lineage=False), snap(book_age=None), snap(gen(**GATE_CASES[0][1])),
             snap(catalog=replace(CATALOG, buy_enabled=False))]
    for s in cases:
        sc = build_scenario(CFG, s)
        assert_safety(sc)
        assert sc.direction in ("LONG", "SHORT", "WAIT", "NO_TRADE", "INSUFFICIENT_DATA")
    assert_safety(build_scenario(replace(CFG, fee_rate_per_side=None), snap()))


def test_inputs_are_not_mutated():
    s = snap()
    before = (s.bars_15m, s.bids, s.asks)
    build_scenario(CFG, s)
    assert (s.bars_15m, s.bids, s.asks) == before


# ------------------------------------------------------------------ helpers ---
def _bars(closes):
    return tuple(Bar(START + 900 * i, D(c), D(c) + 1, D(c) - 1, D(c), D(1)) for i, c in enumerate(closes))


def test_trend_helper_classifies_and_refuses_short_history():
    up, down = _bars(range(100, 160)), _bars(range(160, 100, -1))
    assert ms._trend(up, 5, 20)["trend"] == "LONG" and ms._trend(down, 5, 20)["trend"] == "SHORT"
    mixed = _bars([100] * 40 + [101, 99] * 10)
    assert ms._trend(mixed, 5, 20)["trend"] in ("NEUTRAL", "LONG", "SHORT")
    assert ms._trend(_bars(range(10)), 5, 20) is None


def test_vol_regime_needs_history_and_never_guesses():
    assert ms._vol_regime(_bars(range(100, 130)), mi.atr(_bars(range(100, 130)), 14)) is None


def test_last_leg_picks_the_swing_that_anchors_the_stop():
    p = [mi.Swing(1, D(100), "L"), mi.Swing(5, D(120), "H"), mi.Swing(8, D(110), "L"), mi.Swing(12, D(130), "H")]
    assert ms._last_leg(p, "LONG") == (p[2], p[3])
    q = [mi.Swing(1, D(130), "H"), mi.Swing(5, D(110), "L"), mi.Swing(8, D(125), "H"), mi.Swing(12, D(105), "L")]
    assert ms._last_leg(q, "SHORT") == (q[2], q[3])
    assert ms._last_leg([mi.Swing(3, D(120), "H")], "LONG") is None and ms._last_leg([], "SHORT") is None


def test_formatting_helpers():
    assert ms._s(None) == "UNAVAILABLE" and ms._s(D("1.23456789")) == "1.2346"
    sc = MarginScenario(symbol="X", analysis_ts=1)
    assert sc.direction == "INSUFFICIENT_DATA" and sc.evidence_for() == [] and sc.evidence_against() == []
    sc.direction = "LONG"
    sc.evidence = [{"supports": "LONG"}, {"supports": "SHORT"}, {"supports": "NEUTRAL"}]
    assert len(sc.evidence_for()) == 1 and len(sc.evidence_against()) == 1


def test_bars_problem_accepts_clean_series():
    assert ms._bars_problem(LONG_BARS) is None
