"""Paper-only Nobitex Margin risk engine.

Pure Decimal arithmetic. No network, no database, no order or account access.
Everything here is research/paper: MODE=PAPER_ONLY, DRY_RUN=True,
LIVE_TRADING_ENABLED=False are constants and are echoed in every result.

Rules enforced:
* Position size comes from the risk budget and the stop distance first.
  Leverage only checks margin sufficiency; it never enlarges the budget.
* The budget cap includes fees and book-derived slippage at the stop.
* Missing/stale inputs -> UNAVAILABLE with a reason. Nothing is assumed.
* Liquidation distance and margin holding cost are always UNAVAILABLE
  (no verified Nobitex rules are available to this engine).
* All prices must be IRR (rial). Candle prices stored in TOMAN must be
  converted with to_irr() by the caller; a 10x mismatch against the live
  book is rejected as UNIT_MISMATCH.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Iterable, Sequence

MODE = "PAPER_ONLY"
DRY_RUN = True
LIVE_TRADING_ENABLED = False
UNAVAILABLE = "UNAVAILABLE"
CONFIG_VERSION = 1
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "margin_risk.json"
_QTY_DEFAULT_STEP = Decimal("0.00000001")
_ZERO = Decimal(0)
_ONE = Decimal(1)
_BPS = Decimal(10000)


class ConfigError(ValueError):
    """Invalid or tampered risk configuration."""


# --------------------------------------------------------------- numerics ---
def _d(value: Any, name: str) -> Decimal:
    """Strict Decimal parsing: float and bool are rejected on purpose."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"{name}: float/bool not allowed; pass Decimal, int or str")
    if isinstance(value, Decimal):
        out = value
    elif isinstance(value, (int, str)):
        try:
            out = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"{name}: not a number: {value!r}") from exc
    else:
        raise TypeError(f"{name}: unsupported type {type(value).__name__}")
    if not out.is_finite():
        raise ValueError(f"{name}: must be finite")
    return out


def _opt(value: Any, name: str) -> Decimal | None:
    return None if value is None else _d(value, name)


def _fmt(value: Decimal) -> str:
    return format(value, "f")


def _floor(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def to_irr(value: Any, unit: str) -> Decimal:
    """Convert a price to IRR. Nobitex UDF candles for IRT markets are TOMAN."""
    amount = _d(value, "price")
    unit_u = str(unit).upper()
    if unit_u == "IRR":
        return amount
    if unit_u == "TOMAN":
        return amount * Decimal(10)
    raise ValueError(f"unknown price unit: {unit!r}")


# ----------------------------------------------------------------- config ---
@dataclass(frozen=True)
class RiskConfig:
    paper_capital_irr: Decimal = Decimal("50000000")       # 5,000,000 TOMAN = 50,000,000 IRR (1 toman = 10 IRR)
    risk_pct: Decimal = Decimal("1")                       # percent of capital per trade
    max_nominal_risk_budget_irr: Decimal | None = Decimal("500000")   # 50,000 TOMAN = 500,000 IRR
    fee_rate_per_side: Decimal | None = None               # verified rate required; None -> UNAVAILABLE
    leverage_selected: Decimal | None = None               # user ceiling for margin check only
    max_collateral_utilization: Decimal = Decimal("1")
    max_depth_participation: Decimal = Decimal("0.2")      # share of visible depth we may take
    depth_band_bps: Decimal = Decimal("25")
    max_book_age_s: Decimal = Decimal("120")
    qty_step: Decimal | None = None
    min_winning_score: Decimal = Decimal("0.60")
    min_evidence_edge: Decimal = Decimal("0.20")
    direction_mode: str = "STRONGEST_EVIDENCE_ONLY"

    def __post_init__(self) -> None:
        for name in ("paper_capital_irr", "risk_pct", "max_collateral_utilization",
                     "max_depth_participation", "depth_band_bps", "max_book_age_s",
                     "min_winning_score", "min_evidence_edge"):
            object.__setattr__(self, name, _d(getattr(self, name), name))
        for name in ("max_nominal_risk_budget_irr", "fee_rate_per_side",
                     "leverage_selected", "qty_step"):
            object.__setattr__(self, name, _opt(getattr(self, name), name))
        problems: list[str] = []
        if self.paper_capital_irr <= 0:
            problems.append("paper_capital_irr must be > 0")
        if not (_ZERO < self.risk_pct <= 5):
            problems.append("risk_pct must be in (0, 5]")
        if self.max_nominal_risk_budget_irr is not None and self.max_nominal_risk_budget_irr <= 0:
            problems.append("max_nominal_risk_budget_irr must be > 0 or null")
        if self.fee_rate_per_side is not None and not (_ZERO <= self.fee_rate_per_side <= Decimal("0.05")):
            problems.append("fee_rate_per_side must be in [0, 0.05] or null")
        if self.leverage_selected is not None and self.leverage_selected < 1:
            problems.append("leverage_selected must be >= 1 or null")
        if not (_ZERO < self.max_collateral_utilization <= 1):
            problems.append("max_collateral_utilization must be in (0, 1]")
        if not (_ZERO < self.max_depth_participation <= 1):
            problems.append("max_depth_participation must be in (0, 1]")
        if not (_ZERO < self.depth_band_bps <= 500):
            problems.append("depth_band_bps must be in (0, 500]")
        if self.max_book_age_s <= 0:
            problems.append("max_book_age_s must be > 0")
        if self.qty_step is not None and self.qty_step <= 0:
            problems.append("qty_step must be > 0 or null")
        if not (_ZERO < self.min_winning_score <= 1):
            problems.append("min_winning_score must be in (0, 1]")
        if not (_ZERO <= self.min_evidence_edge < 1):
            problems.append("min_evidence_edge must be in [0, 1)")
        if self.direction_mode != "STRONGEST_EVIDENCE_ONLY":
            problems.append("direction_mode must be STRONGEST_EVIDENCE_ONLY")
        if problems:
            raise ConfigError("; ".join(problems))

    @property
    def risk_budget_irr(self) -> Decimal:
        """Nominal budget: risk_pct of capital, capped by the maximum nominal budget."""
        budget = self.paper_capital_irr * self.risk_pct / Decimal(100)
        if self.max_nominal_risk_budget_irr is not None:
            budget = min(budget, self.max_nominal_risk_budget_irr)
        return budget


def default_config() -> RiskConfig:
    return RiskConfig()


_DECIMAL_FIELDS = (
    "paper_capital_irr", "risk_pct", "max_nominal_risk_budget_irr", "fee_rate_per_side",
    "leverage_selected", "max_collateral_utilization", "max_depth_participation",
    "depth_band_bps", "max_book_age_s", "qty_step", "min_winning_score", "min_evidence_edge",
)


def config_to_dict(cfg: RiskConfig) -> dict[str, Any]:
    out: dict[str, Any] = {
        "version": CONFIG_VERSION,
        "mode": MODE,
        "dry_run": DRY_RUN,
        "live_trading_enabled": LIVE_TRADING_ENABLED,
        "direction_mode": cfg.direction_mode,
    }
    for name in _DECIMAL_FIELDS:
        value = getattr(cfg, name)
        out[name] = None if value is None else _fmt(value)
    return out


def config_from_dict(data: dict[str, Any]) -> RiskConfig:
    if not isinstance(data, dict):
        raise ConfigError("config must be a JSON object")
    if data.get("mode") != MODE or data.get("dry_run") is not True \
            or data.get("live_trading_enabled") is not False:
        raise ConfigError("safety constants must be mode=PAPER_ONLY, dry_run=true, live_trading_enabled=false")
    allowed = {"version", "mode", "dry_run", "live_trading_enabled", "direction_mode", *_DECIMAL_FIELDS}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"unknown config keys: {unknown}")
    if data.get("version") != CONFIG_VERSION:
        raise ConfigError(f"unsupported config version: {data.get('version')!r}")
    kwargs: dict[str, Any] = {}
    for name in _DECIMAL_FIELDS:
        if name in data:
            raw = data[name]
            if raw is not None and not isinstance(raw, (str, int)):
                raise ConfigError(f"{name}: store numbers as strings")
            kwargs[name] = raw
    if "direction_mode" in data:
        kwargs["direction_mode"] = data["direction_mode"]
    try:
        return RiskConfig(**kwargs)
    except (TypeError, ValueError) as exc:
        raise ConfigError(str(exc)) from exc


def save_config(cfg: RiskConfig, path: Path | str | None = None) -> Path:
    """Atomic write (temp file + replace) of a validated configuration."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(config_to_dict(cfg), indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def load_config(path: Path | str | None = None) -> tuple[RiskConfig, list[str]]:
    """Load the config. Missing/corrupt/tampered files fall back to defaults with a warning."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not target.exists():
        return default_config(), [f"CONFIG_MISSING:{target.name}: defaults in use"]
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return config_from_dict(data), []
    except (OSError, json.JSONDecodeError, ConfigError) as exc:
        return default_config(), [f"CONFIG_REJECTED:{target.name}: {exc}; defaults in use"]


def restore_defaults(path: Path | str | None = None) -> RiskConfig:
    cfg = default_config()
    save_config(cfg, path)
    return cfg


# ------------------------------------------------------ direction selection ---
@dataclass(frozen=True)
class DirectionDecision:
    direction: str | None
    reason: str
    long_score: Decimal
    short_score: Decimal


def select_direction(cfg: RiskConfig, long_score: Any, short_score: Any, *,
                     long_vetoes: Sequence[str] = (), short_vetoes: Sequence[str] = ()) -> DirectionDecision:
    """Strongest-evidence-only. Scores are in [0, 1]. No valid edge -> no direction."""
    ls, ss = _d(long_score, "long_score"), _d(short_score, "short_score")
    for name, val in (("long_score", ls), ("short_score", ss)):
        if not (_ZERO <= val <= _ONE):
            raise ValueError(f"{name} must be in [0, 1]")
    best, other = (ls, ss) if ls >= ss else (ss, ls)
    winner = "LONG" if ls > ss else "SHORT" if ss > ls else None
    if winner is None:
        return DirectionDecision(None, "NO_VALID_EDGE:TIE", ls, ss)
    if best < cfg.min_winning_score:
        return DirectionDecision(None, "NO_VALID_EDGE:SCORE_BELOW_MINIMUM", ls, ss)
    if best - other < cfg.min_evidence_edge:
        return DirectionDecision(None, "NO_VALID_EDGE:MARGIN_BELOW_MINIMUM", ls, ss)
    vetoes = tuple(long_vetoes if winner == "LONG" else short_vetoes)
    if vetoes:
        return DirectionDecision(None, "VETOED:" + ",".join(vetoes), ls, ss)
    return DirectionDecision(winner, "STRONGEST_EVIDENCE", ls, ss)


# ----------------------------------------------------------- order book ---
Level = tuple[Decimal, Decimal]


def _norm_levels(levels: Iterable[Any], *, descending: bool, name: str) -> list[Level]:
    out: list[Level] = []
    for pair in levels or ():
        price, qty = _d(pair[0], f"{name}.price"), _d(pair[1], f"{name}.qty")
        if price > 0 and qty > 0:
            out.append((price, qty))
    out.sort(key=lambda lv: lv[0], reverse=descending)
    return out


def _vwap(levels: list[Level], qty: Decimal) -> Decimal | None:
    """Volume-weighted fill price for qty walking the book best-first; None if too thin."""
    if qty <= 0:
        return levels[0][0]
    remaining, cost = qty, _ZERO
    for price, size in levels:
        take = min(size, remaining)
        cost += price * take
        remaining -= take
        if remaining <= 0:
            return cost / qty
    return None


def _band_depth(levels: list[Level], *, buy_side_asks: bool, band_bps: Decimal) -> Decimal:
    best = levels[0][0]
    if buy_side_asks:
        limit = best * (_ONE + band_bps / _BPS)
        return sum((q for p, q in levels if p <= limit), _ZERO)
    limit = best * (_ONE - band_bps / _BPS)
    return sum((q for p, q in levels if p >= limit), _ZERO)


def normalize_book(bids: Iterable[Any], asks: Iterable[Any]) -> tuple[list[Level], list[Level]]:
    """Public helper: validated (bids best-first, asks best-first)."""
    return (_norm_levels(bids, descending=True, name="bids"),
            _norm_levels(asks, descending=False, name="asks"))


def band_depth(levels: list[Level], *, asks: bool, band_bps: Decimal) -> Decimal:
    """Public helper: visible quantity within band_bps of the best level of one side."""
    return _band_depth(levels, buy_side_asks=asks, band_bps=band_bps) if levels else _ZERO


# ------------------------------------------------------------------ plan ---
@dataclass
class RiskPlan:
    status: str = UNAVAILABLE            # OK | OK_REDUCED | UNAVAILABLE
    side: str | None = None
    mode: str = MODE
    dry_run: bool = DRY_RUN
    live_trading_enabled: bool = LIVE_TRADING_ENABLED
    paper_capital_irr: Decimal | None = None
    risk_pct: Decimal | None = None
    risk_budget_irr: Decimal | None = None
    price_unit: str = "IRR"
    entry: Decimal | None = None
    stop: Decimal | None = None
    stop_distance: Decimal | None = None
    entry_order_type: str | None = None
    qty_risk_only: Decimal | None = None   # informational; position_qty is the validated size
    position_qty: Decimal | None = None
    notional_irr: Decimal | None = None
    max_loss_at_stop_irr: Decimal | None = None
    fees_at_stop_irr: Decimal | None = None
    slippage_at_stop_irr: Decimal | None = None
    slippage_entry_per_unit: Decimal | None = None
    slippage_exit_per_unit: Decimal | None = None
    slippage_basis: str = UNAVAILABLE      # BOOK_ESTIMATE when derived from a fresh Nobitex book
    risk_utilization: Decimal | None = None
    limiting_factor: str | None = None     # RISK_BUDGET | DEPTH | MARGIN
    margin_status: str = UNAVAILABLE       # PASS | REDUCED | UNAVAILABLE
    collateral_irr: Decimal | None = None
    leverage_limit: Decimal | None = None
    leverage_limit_source: str = UNAVAILABLE
    min_required_leverage: Decimal | None = None
    required_margin_irr: Decimal | None = None
    targets: list[dict[str, Any]] = field(default_factory=list)
    liquidation_distance: str = UNAVAILABLE
    margin_holding_cost: str = UNAVAILABLE
    unavailable: list[dict[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        def conv(v: Any) -> Any:
            if isinstance(v, Decimal):
                return _fmt(v)
            if isinstance(v, dict):
                return {k: conv(x) for k, x in v.items()}
            if isinstance(v, list):
                return [conv(x) for x in v]
            return v
        return {k: conv(v) for k, v in self.__dict__.items()}


def _fail(plan: RiskPlan, component: str, reason: str) -> None:
    plan.unavailable.append({"component": component, "reason": reason})


def compute_risk_plan(
    cfg: RiskConfig,
    *,
    side: str,
    entry: Any,
    stop: Any,
    targets: Sequence[Any],
    price_unit: str = "IRR",
    entry_order_type: str = "MARKET",
    bids: Iterable[Any] = (),
    asks: Iterable[Any] = (),
    book_age_s: Any = None,
    exchange_max_leverage: Any = None,
    exchange_leverage_status: str = UNAVAILABLE,
) -> RiskPlan:
    """Size a paper margin position from budget and stop. Never raises for missing data."""
    plan = RiskPlan(
        side=str(side).upper(), paper_capital_irr=cfg.paper_capital_irr, risk_pct=cfg.risk_pct,
        risk_budget_irr=cfg.risk_budget_irr, price_unit=str(price_unit).upper(),
        entry_order_type=str(entry_order_type).upper(),
    )
    # ---- structural validation --------------------------------------------
    if plan.side not in ("LONG", "SHORT"):
        _fail(plan, "SIDE", "INVALID_SIDE")
        return plan
    if plan.price_unit != "IRR":
        _fail(plan, "PRICE_UNIT", "PRICE_UNIT_MUST_BE_IRR_CONVERT_WITH_to_irr")
        return plan
    if plan.entry_order_type not in ("MARKET", "LIMIT"):
        _fail(plan, "ENTRY_ORDER_TYPE", "INVALID_ENTRY_ORDER_TYPE")
        return plan
    e, s = _d(entry, "entry"), _d(stop, "stop")
    tps = [_d(t, "target") for t in targets]
    long_side = plan.side == "LONG"
    if e <= 0 or s <= 0:
        _fail(plan, "PRICES", "NON_POSITIVE_PRICE")
        return plan
    plan.entry, plan.stop = e, s
    if (long_side and not s < e) or (not long_side and not s > e):
        _fail(plan, "STOP", "INVALID_STOP_SIDE")
        return plan
    if not tps or len(tps) > 3:
        _fail(plan, "TARGETS", "NEED_1_TO_3_TARGETS")
        return plan
    ascending = all(a <= b for a, b in zip(tps, tps[1:]))
    descending = all(a >= b for a, b in zip(tps, tps[1:]))
    if not (ascending if long_side else descending):
        _fail(plan, "TARGETS", "TARGETS_NOT_MONOTONIC")
        return plan
    if not all((t > e) if long_side else (t < e) for t in tps):
        _fail(plan, "TARGETS", "TARGET_ON_WRONG_SIDE_OF_ENTRY")
        return plan
    dist = abs(e - s)
    plan.stop_distance = dist
    budget = cfg.risk_budget_irr
    fee = cfg.fee_rate_per_side

    # ---- required inputs ---------------------------------------------------
    if fee is None:
        _fail(plan, "FEE_RATE", "NO_VERIFIED_FEE_RATE_CONFIGURED")
    bid_levels = _norm_levels(bids, descending=True, name="bids")
    ask_levels = _norm_levels(asks, descending=False, name="asks")
    book_ok = False
    if not bid_levels or not ask_levels:
        reason = "BOOK_MISSING"
    elif bid_levels[0][0] >= ask_levels[0][0]:
        reason = "BOOK_CROSSED"
    else:
        reason = ""
        mid = (bid_levels[0][0] + ask_levels[0][0]) / 2
        ratio = e / mid
        if ratio > 5 or ratio < Decimal("0.2"):
            reason = "UNIT_MISMATCH_ENTRY_VS_BOOK"
        elif book_age_s is None:
            reason = "BOOK_AGE_UNKNOWN"
        else:
            age = _d(book_age_s, "book_age_s")
            if age < 0 or age > cfg.max_book_age_s:
                reason = "BOOK_STALE"
        book_ok = reason == ""
    if not book_ok:
        _fail(plan, "SLIPPAGE", reason)
        _fail(plan, "DEPTH_LIMIT", reason)
    lev_status = str(exchange_leverage_status).upper()
    ex_lev = _opt(exchange_max_leverage, "exchange_max_leverage")
    limit: Decimal | None = None
    if ex_lev is not None and ex_lev >= 1 and lev_status == "REAL":
        limit, plan.leverage_limit_source = ex_lev, "EXCHANGE_CATALOG"
        if cfg.leverage_selected is not None and cfg.leverage_selected < limit:
            limit, plan.leverage_limit_source = cfg.leverage_selected, "USER_INPUT"
    elif cfg.leverage_selected is not None:
        limit, plan.leverage_limit_source = cfg.leverage_selected, "USER_INPUT"
        plan.notes.append(f"EXCHANGE_LEVERAGE_UNVERIFIED:{lev_status}")
    else:
        _fail(plan, "MARGIN_LEVERAGE", f"EXCHANGE_LEVERAGE_{lev_status}_AND_NO_USER_LEVERAGE")
    plan.leverage_limit = limit
    plan.collateral_irr = cfg.paper_capital_irr * cfg.max_collateral_utilization
    plan.notes.append("LIQUIDATION_AND_HOLDING_COST_UNVERIFIED")

    cost_inputs_ok = fee is not None and book_ok
    if not cost_inputs_ok:
        return plan

    # ---- cost model (fresh Nobitex book) ----------------------------------
    market_entry = plan.entry_order_type == "MARKET"
    entry_levels = ask_levels if long_side else bid_levels      # we lift asks to buy, hit bids to sell
    exit_levels = bid_levels if long_side else ask_levels       # stop closes against the other side
    step = cfg.qty_step or _QTY_DEFAULT_STEP

    def slip_in(q: Decimal) -> Decimal | None:
        if not market_entry:
            return _ZERO
        fill = _vwap(entry_levels, q)
        if fill is None:
            return None
        return fill - entry_levels[0][0] if long_side else entry_levels[0][0] - fill

    def slip_out(q: Decimal) -> Decimal | None:
        fill = _vwap(exit_levels, q)
        if fill is None:
            return None
        return exit_levels[0][0] - fill if long_side else fill - exit_levels[0][0]

    def loss_parts(q: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal] | None:
        si, so = slip_in(q), slip_out(q)
        if si is None or so is None:
            return None
        entry_fill = e + si if long_side else e - si
        exit_fill = s - so if long_side else s + so
        gross = abs(entry_fill - exit_fill) * q
        fees = fee * (entry_fill + exit_fill) * q
        slip_total = (si + so) * q
        return gross + fees, fees, slip_total, si, so

    def total_loss(q: Decimal) -> Decimal:
        parts = loss_parts(q)
        return Decimal("Infinity") if parts is None else parts[0]

    with localcontext() as ctx:
        ctx.prec = 50
        depth_entry = _band_depth(entry_levels, buy_side_asks=long_side, band_bps=cfg.depth_band_bps)
        depth_exit = _band_depth(exit_levels, buy_side_asks=not long_side, band_bps=cfg.depth_band_bps)
        q_depth = min(depth_entry, depth_exit) * cfg.max_depth_participation
        q_budget = budget / dist
        q_hi = min(q_budget, q_depth)
        limiting = "RISK_BUDGET" if q_budget <= q_depth else "DEPTH"
        if total_loss(q_hi) <= budget:
            q = q_hi
        else:
            lo, hi = _ZERO, q_hi
            for _ in range(120):
                mid_q = (lo + hi) / 2
                if total_loss(mid_q) <= budget:
                    lo = mid_q
                else:
                    hi = mid_q
            q = lo
            limiting = "RISK_BUDGET"
        q = _floor(q, step)
        plan.qty_risk_only = q if q > 0 else None
        if q <= 0:
            _fail(plan, "POSITION_SIZE", "QTY_BELOW_STEP_OR_DEPTH_TOO_THIN")
            return plan
        if plan.unavailable:                      # e.g. margin leverage unknown: no validated size
            return plan

        # ---- margin sufficiency (never raises the risk budget) -----------
        assert limit is not None
        notional = q * e
        plan.margin_status = "PASS"
        if notional / limit > plan.collateral_irr:
            q_margin = _floor(plan.collateral_irr * limit / e, step)
            if q_margin <= 0:
                _fail(plan, "MARGIN", "COLLATERAL_TOO_SMALL_FOR_ANY_SIZE")
                plan.margin_status = UNAVAILABLE
                return plan
            q, limiting, plan.margin_status = min(q, q_margin), "MARGIN", "REDUCED"
            notional = q * e
        parts = loss_parts(q)
        assert parts is not None
        total, fees, slip_total, si, so = parts
        entry_fill = e + si if long_side else e - si
        plan.position_qty = q
        plan.notional_irr = notional
        plan.max_loss_at_stop_irr = total
        plan.fees_at_stop_irr = fees
        plan.slippage_at_stop_irr = slip_total
        plan.slippage_entry_per_unit, plan.slippage_exit_per_unit = si, so
        plan.slippage_basis = "BOOK_ESTIMATE" if market_entry else "BOOK_ESTIMATE_EXIT_ONLY_LIMIT_ENTRY"
        plan.risk_utilization = total / budget
        plan.limiting_factor = limiting
        plan.min_required_leverage = max(_ONE, notional / plan.collateral_irr)
        plan.required_margin_irr = notional / limit
        plan.status = "OK" if plan.margin_status == "PASS" else "OK_REDUCED"
        if not market_entry:
            plan.notes.append("LIMIT_ENTRY_FILL_NOT_GUARANTEED")
        for index, tp in enumerate(tps, start=1):
            gross_pnl = q * ((tp - entry_fill) if long_side else (entry_fill - tp))
            tp_fees = fee * (entry_fill + tp) * q
            net = gross_pnl - tp_fees
            plan.targets.append({
                "label": f"TP{index}", "price": tp,
                "gross_rr": abs(tp - e) / dist,
                "gross_pnl_irr": gross_pnl, "fees_irr": tp_fees, "net_pnl_irr": net,
                "net_rr": net / total if total > 0 else None,
            })
    return plan
