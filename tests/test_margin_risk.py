"""Tests for the paper-only Margin risk engine (atlas.analysis.margin_risk)."""
from __future__ import annotations

import ast
import json
import re
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from atlas.analysis import margin_risk as mr
from atlas.analysis.margin_risk import (
    ConfigError, RiskConfig, compute_risk_plan, default_config, load_config,
    restore_defaults, save_config, select_direction, to_irr,
)

CFG = RiskConfig(fee_rate_per_side=D("0.001"), leverage_selected=D("2"))


def deep_book(best_bid=100, best_ask=101, qty=10_000_000):  # deep enough that DEPTH never binds at a 500,000 IRR budget
    return {"bids": [(D(best_bid), D(qty))], "asks": [(D(best_ask), D(qty))]}


def plan(cfg=CFG, *, side="LONG", entry=101, stop=99, targets=(103, 105, 107), book=None,
         age=5, order="MARKET", ex_lev=5, ex_status="REAL"):
    book = deep_book() if book is None else book
    return compute_risk_plan(
        cfg, side=side, entry=D(entry), stop=D(stop), targets=[D(t) for t in targets],
        entry_order_type=order, bids=book["bids"], asks=book["asks"], book_age_s=D(age) if age is not None else None,
        exchange_max_leverage=D(ex_lev) if ex_lev is not None else None, exchange_leverage_status=ex_status,
    )


def components(p):
    return {u["component"]: u["reason"] for u in p.unavailable}


# ------------------------------------------------------------ budget/config ---
def test_default_settings_match_final_spec():
    cfg = default_config()
    assert cfg.paper_capital_irr == D("50000000")      # 5,000,000 TOMAN
    assert cfg.risk_pct == D("1")
    assert cfg.max_nominal_risk_budget_irr == D("500000")  # 50,000 TOMAN
    assert cfg.risk_budget_irr == D("500000")
    assert cfg.direction_mode == "STRONGEST_EVIDENCE_ONLY"
    assert cfg.fee_rate_per_side is None          # never assumed


def test_budget_is_pct_of_capital_capped_by_nominal_max():
    assert replace(default_config(), paper_capital_irr=D("50000000")).risk_budget_irr == D("500000")
    assert replace(default_config(), paper_capital_irr=D("100000000")).risk_budget_irr == D("500000")   # capped
    assert replace(default_config(), paper_capital_irr=D("1000000")).risk_budget_irr == D("10000")
    assert replace(default_config(), max_nominal_risk_budget_irr=None,
                   paper_capital_irr=D("50000000")).risk_budget_irr == D("500000")


@pytest.mark.parametrize("kwargs", [
    {"risk_pct": D("6")}, {"risk_pct": D("0")}, {"paper_capital_irr": D("0")},
    {"fee_rate_per_side": D("0.5")}, {"leverage_selected": D("0.5")},
    {"max_collateral_utilization": D("1.5")}, {"max_depth_participation": D("0")},
    {"direction_mode": "BOTH"},
])
def test_invalid_config_rejected(kwargs):
    with pytest.raises(ConfigError):
        replace(default_config(), **kwargs)


def test_float_inputs_rejected_everywhere():
    with pytest.raises(TypeError):
        RiskConfig(risk_pct=1.0)
    with pytest.raises(TypeError):
        compute_risk_plan(CFG, side="LONG", entry=101.0, stop=D(99), targets=[D(103)])
    with pytest.raises(TypeError):
        select_direction(CFG, 0.8, 0.2)


def test_config_roundtrip_and_safety_constants(tmp_path):
    path = tmp_path / "margin_risk.json"
    cfg = replace(default_config(), paper_capital_irr=D("8000000"), risk_pct=D("0.5"),
                  fee_rate_per_side=D("0.0015"), leverage_selected=D("3"))
    save_config(cfg, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mode"] == "PAPER_ONLY" and data["dry_run"] is True and data["live_trading_enabled"] is False
    loaded, warnings = load_config(path)
    assert loaded == cfg and warnings == []
    assert [p.name for p in tmp_path.iterdir()] == ["margin_risk.json"]      # atomic: no temp leftovers


def test_missing_config_falls_back_to_defaults(tmp_path):
    cfg, warnings = load_config(tmp_path / "absent.json")
    assert cfg == default_config() and warnings and warnings[0].startswith("CONFIG_MISSING")


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(live_trading_enabled=True),
    lambda d: d.update(dry_run=False),
    lambda d: d.update(mode="LIVE"),
    lambda d: d.update(surprise="x"),
    lambda d: d.update(risk_pct="9"),
    lambda d: d.update(risk_pct=1.0),
    lambda d: d.update(version=99),
])
def test_tampered_or_invalid_config_rejected_with_defaults(tmp_path, mutate):
    path = tmp_path / "margin_risk.json"
    save_config(default_config(), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    cfg, warnings = load_config(path)
    assert cfg == default_config()
    assert warnings and warnings[0].startswith("CONFIG_REJECTED")


def test_corrupt_json_rejected(tmp_path):
    path = tmp_path / "margin_risk.json"
    path.write_text("{not json", encoding="utf-8")
    cfg, warnings = load_config(path)
    assert cfg == default_config() and warnings[0].startswith("CONFIG_REJECTED")


def test_restore_defaults_overwrites_user_values(tmp_path):
    path = tmp_path / "margin_risk.json"
    save_config(replace(default_config(), risk_pct=D("2")), path)
    assert restore_defaults(path) == default_config()
    assert load_config(path)[0] == default_config()


# --------------------------------------------------------------- sizing core ---
def test_long_sizing_includes_fees_and_stays_within_budget():
    p = plan()
    assert p.status == "OK" and p.limiting_factor == "RISK_BUDGET"
    # loss/unit = 2 (stop distance) + 0.001*(101+99) = 2.2 -> 500,000/2.2
    assert p.position_qty == D("227272.72727272")
    assert D("499999.99") <= p.max_loss_at_stop_irr <= D("500000")
    assert p.fees_at_stop_irr == D("0.001") * D(200) * p.position_qty
    assert p.slippage_at_stop_irr == 0 and p.slippage_basis == "BOOK_ESTIMATE"
    assert p.notional_irr == p.position_qty * D(101)


def test_short_sizing_symmetric():
    p = plan(side="SHORT", entry=100, stop=102, targets=(98, 96, 94))
    assert p.status == "OK" and p.side == "SHORT"
    assert p.position_qty > 0 and p.max_loss_at_stop_irr <= D("500000")
    assert [t["gross_rr"] for t in p.targets] == [D(1), D(2), D(3)]


def test_slippage_from_book_reduces_size_and_respects_budget():
    book = {"bids": [(D(100), D(100)), (D("99.8"), D(1_000_000))],
            "asks": [(D(101), D(100)), (D("101.2"), D(1_000_000))]}
    cfg = replace(CFG, depth_band_bps=D("50"), max_depth_participation=D("1"))
    flat = plan(cfg)
    thin = plan(cfg, book=book)
    assert thin.status == "OK"
    assert thin.position_qty < flat.position_qty
    assert thin.slippage_entry_per_unit > 0 and thin.slippage_exit_per_unit > 0
    assert thin.slippage_at_stop_irr > 0
    assert D("499999.99") <= thin.max_loss_at_stop_irr <= D("500000")


def test_limit_entry_has_no_entry_slippage_and_flags_fill_risk():
    book = {"bids": [(D(100), D(100)), (D("99.8"), D(1_000_000))],
            "asks": [(D(101), D(100)), (D("101.2"), D(1_000_000))]}
    cfg = replace(CFG, depth_band_bps=D("50"), max_depth_participation=D("1"))
    market, limit = plan(cfg, book=book), plan(cfg, book=book, order="LIMIT")
    assert limit.slippage_entry_per_unit == 0 and limit.position_qty > market.position_qty
    assert "LIMIT_ENTRY_FILL_NOT_GUARANTEED" in limit.notes


def test_depth_limit_caps_volume():
    book = {"bids": [(D(100), D(100)), (D("99.9"), D(100))],
            "asks": [(D(101), D(100)), (D("101.1"), D(100))]}
    p = plan(book=book)
    assert p.status == "OK" and p.limiting_factor == "DEPTH"
    assert p.position_qty == D(40)                       # 20% of 200 visible units


def test_leverage_never_changes_risk_based_size():
    low = plan(replace(CFG, leverage_selected=D("2")))
    high = plan(replace(CFG, leverage_selected=D("5")))
    assert low.position_qty == high.position_qty
    assert low.max_loss_at_stop_irr == high.max_loss_at_stop_irr <= D("500000")


def test_margin_shortfall_reduces_size_never_raises_risk():
    p = plan(entry=101, stop="100.9", targets=("101.2", "101.4", "101.6"))
    assert p.status == "OK_REDUCED" and p.limiting_factor == "MARGIN" and p.margin_status == "REDUCED"
    assert p.position_qty == D("990099.00990099")        # floor(50,000,000 * 2 / 101)
    assert p.max_loss_at_stop_irr < D("500000")
    assert p.required_margin_irr <= p.collateral_irr


def test_margin_pass_reports_minimum_leverage():
    p = plan()
    assert p.margin_status == "PASS" and p.min_required_leverage == D(1)
    assert p.leverage_limit == D(2) and p.leverage_limit_source == "USER_INPUT"


def test_exchange_leverage_used_as_cap_when_fresh_and_lower():
    p = plan(replace(CFG, leverage_selected=D("10")), ex_lev=5)
    assert p.leverage_limit == D(5) and p.leverage_limit_source == "EXCHANGE_CATALOG"


def test_stale_exchange_leverage_without_user_value_is_unavailable():
    p = plan(replace(CFG, leverage_selected=None), ex_status="STALE")
    assert p.status == "UNAVAILABLE" and p.position_qty is None
    assert "MARGIN_LEVERAGE" in components(p)
    assert p.qty_risk_only == D("227272.72727272")          # informational only


def test_stale_exchange_leverage_with_user_value_is_flagged():
    p = plan(ex_status="STALE")
    assert p.status == "OK" and p.leverage_limit_source == "USER_INPUT"
    assert "EXCHANGE_LEVERAGE_UNVERIFIED:STALE" in p.notes


# ------------------------------------------------------------- unavailable ---
def test_missing_fee_rate_is_unavailable_not_assumed():
    p = plan(replace(CFG, fee_rate_per_side=None))
    assert p.status == "UNAVAILABLE" and p.position_qty is None and p.qty_risk_only is None
    assert components(p)["FEE_RATE"] == "NO_VERIFIED_FEE_RATE_CONFIGURED"


@pytest.mark.parametrize("age,expected", [(500, "BOOK_STALE"), (None, "BOOK_AGE_UNKNOWN")])
def test_stale_or_unknown_book_age_blocks_sizing(age, expected):
    p = plan(age=age)
    assert p.status == "UNAVAILABLE" and p.position_qty is None
    assert components(p)["SLIPPAGE"] == expected and components(p)["DEPTH_LIMIT"] == expected


def test_missing_and_crossed_book():
    assert components(plan(book={"bids": [], "asks": []}))["SLIPPAGE"] == "BOOK_MISSING"
    crossed = {"bids": [(D(102), D(10))], "asks": [(D(101), D(10))]}
    assert components(plan(book=crossed))["SLIPPAGE"] == "BOOK_CROSSED"


def test_toman_irr_unit_mismatch_is_rejected():
    book = {"bids": [(D(1000), D(10))], "asks": [(D(1010), D(10))]}   # book in IRR, entry in TOMAN
    p = plan(book=book)
    assert p.status == "UNAVAILABLE" and components(p)["SLIPPAGE"] == "UNIT_MISMATCH_ENTRY_VS_BOOK"


@pytest.mark.parametrize("kwargs,component,reason", [
    ({"stop": 102}, "STOP", "INVALID_STOP_SIDE"),
    ({"side": "SHORT"}, "STOP", "INVALID_STOP_SIDE"),
    ({"targets": (100, 103)}, "TARGETS", "TARGET_ON_WRONG_SIDE_OF_ENTRY"),
    ({"targets": (105, 103)}, "TARGETS", "TARGETS_NOT_MONOTONIC"),
    ({"targets": (103, 104, 105, 106)}, "TARGETS", "NEED_1_TO_3_TARGETS"),
    ({"side": "FLAT"}, "SIDE", "INVALID_SIDE"),
])
def test_invalid_trade_geometry_is_unavailable(kwargs, component, reason):
    p = plan(**kwargs)
    assert p.status == "UNAVAILABLE" and components(p) == {component: reason}


def test_non_irr_price_unit_rejected():
    p = compute_risk_plan(CFG, side="LONG", entry=D(101), stop=D(99), targets=[D(103)],
                          price_unit="TOMAN", bids=[(D(100), D(10))], asks=[(D(101), D(10))], book_age_s=D(1))
    assert p.status == "UNAVAILABLE" and "PRICE_UNIT" in components(p)


def test_liquidation_and_holding_cost_always_unavailable():
    p = plan()
    assert p.liquidation_distance == "UNAVAILABLE" and p.margin_holding_cost == "UNAVAILABLE"
    assert "LIQUIDATION_AND_HOLDING_COST_UNVERIFIED" in p.notes


# ---------------------------------------------------------- targets / paper ---
def test_targets_have_independent_rr_and_costs():
    p = plan()
    assert [t["label"] for t in p.targets] == ["TP1", "TP2", "TP3"]
    assert [t["gross_rr"] for t in p.targets] == [D(1), D(2), D(3)]
    nets = [t["net_rr"] for t in p.targets]
    assert nets[0] < nets[1] < nets[2]
    for t in p.targets:
        assert t["net_pnl_irr"] == t["gross_pnl_irr"] - t["fees_irr"]
        assert t["net_rr"] < t["gross_rr"]


def test_paper_state_preserved_in_every_result():
    for p in (plan(), plan(replace(CFG, fee_rate_per_side=None)), plan(stop=102)):
        out = p.to_dict()
        assert out["mode"] == "PAPER_ONLY" and out["dry_run"] is True and out["live_trading_enabled"] is False
        assert out["paper_capital_irr"] == "50000000" and out["risk_budget_irr"] == "500000"
        json.dumps(out)                                   # fully serialisable, no floats/Decimals


def test_all_numeric_outputs_are_decimal():
    p = plan()
    for name in ("position_qty", "notional_irr", "max_loss_at_stop_irr", "fees_at_stop_irr", "risk_utilization"):
        assert isinstance(getattr(p, name), D)
    assert all(isinstance(t["net_pnl_irr"], D) for t in p.targets)


# ------------------------------------------------------- direction selection ---
def test_direction_picks_clear_winner():
    assert select_direction(CFG, D("0.8"), D("0.3")).direction == "LONG"
    assert select_direction(CFG, D("0.3"), D("0.8")).direction == "SHORT"


@pytest.mark.parametrize("ls,ss,reason", [
    ("0.55", "0.10", "NO_VALID_EDGE:SCORE_BELOW_MINIMUM"),
    ("0.70", "0.65", "NO_VALID_EDGE:MARGIN_BELOW_MINIMUM"),
    ("0.60", "0.60", "NO_VALID_EDGE:TIE"),
    ("0", "0", "NO_VALID_EDGE:TIE"),
])
def test_no_direction_without_valid_edge(ls, ss, reason):
    out = select_direction(CFG, D(ls), D(ss))
    assert out.direction is None and out.reason == reason


def test_veto_on_strongest_side_does_not_flip_to_other_side():
    out = select_direction(CFG, D("0.9"), D("0.2"), long_vetoes=["STALE_DATA"])
    assert out.direction is None and out.reason == "VETOED:STALE_DATA"


def test_direction_scores_must_be_in_unit_interval():
    with pytest.raises(ValueError):
        select_direction(CFG, D("1.5"), D("0.1"))


# ----------------------------------------------------------------- units ---
def test_to_irr():
    assert to_irr("13620000019.0", "TOMAN") == D("136200000190.0")
    assert to_irr(D(5), "IRR") == D(5)
    with pytest.raises(ValueError):
        to_irr(D(5), "USD")


# ------------------------------------------------------------ safety/static ---
def test_module_has_no_io_or_trading_surface():
    src = Path(mr.__file__).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "json", "os", "tempfile", "dataclasses", "decimal", "pathlib", "typing"}
    assert not re.search(r"(place|submit|create|cancel)_order|api[_-]?key|secret|requests|urllib|socket|sqlite3|subprocess", src)
    assert "float(" not in src
    assert (mr.MODE, mr.DRY_RUN, mr.LIVE_TRADING_ENABLED) == ("PAPER_ONLY", True, False)


# ------------------------------------------------- TOMAN/IRR unit regression ---
def test_final_capital_and_budget_in_toman_equal_irr_times_ten():
    """Spec: 5,000,000 TOMAN capital, 1% risk, 50,000 TOMAN budget. 1 TOMAN = 10 IRR."""
    cfg = default_config()
    assert cfg.paper_capital_irr == D("5000000") * 10             # 50,000,000 IRR
    assert cfg.risk_budget_irr == D("50000") * 10                 # 500,000 IRR
    assert cfg.paper_capital_irr * cfg.risk_pct / 100 == cfg.risk_budget_irr
    assert to_irr(D("5000000"), "TOMAN") == cfg.paper_capital_irr
    assert to_irr(D("50000"), "TOMAN") == cfg.risk_budget_irr
    assert to_irr(D("500000"), "IRR") == cfg.risk_budget_irr


def test_to_irr_rejects_unknown_unit():
    with pytest.raises(ValueError):
        to_irr(D("1"), "USD")
