"""Conservative, auditable aggregation for the dashboard's paper-bot fleet."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

ZERO = Decimal("0")


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def build_paper_performance_summary(
    bots: Sequence[Mapping[str, Any]],
    fleet_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate only complete data; never convert missing or stale values to zero.

    Closed-trade net PnL includes fees, funding and adverse slippage embedded in
    fills. Open-position MTM deducts entry fee and accrued funding, but does not
    reserve estimated exit fees/slippage; it is therefore not liquidation-net.
    """
    rows = list(bots)
    if not rows:
        return {
            "status": "NOT_CONFIGURED",
            "bot_count": 0,
            "open_positions": 0,
            "allocated_capital": None,
            "realized_net_pnl": None,
            "open_mtm_net_pnl": None,
            "combined_pnl_before_open_exit_costs": None,
            "fees_paid": None,
            "funding_paid_net": None,
            "closed_trades": None,
            "marks_fresh": False,
            "profitability_validation": "NOT_VALIDATED",
            "live_trading_enabled": False,
        }

    open_positions = 0
    open_count_complete = True
    capital_values: list[Decimal] = []
    realized_values: list[Decimal] = []
    fee_values: list[Decimal] = []
    funding_values: list[Decimal] = []
    trade_counts: list[int] = []
    mtm_values: list[Decimal] = []
    marks_fresh = True
    capital_complete = realized_complete = costs_complete = True
    mtm_complete = True

    for bot in rows:
        allocation = bot.get("allocation_policy")
        capital = _decimal(allocation.get("capital_quote")) if isinstance(allocation, Mapping) else None
        if capital is None or capital < ZERO:
            capital_complete = False
        else:
            capital_values.append(capital)

        performance = bot.get("performance")
        if not isinstance(performance, Mapping):
            realized_complete = costs_complete = False
        else:
            realized = _decimal(performance.get("net_pnl"))
            fees = _decimal(performance.get("fees"))
            funding = _decimal(performance.get("funding_paid_net"))
            if realized is None:
                realized_complete = False
            else:
                realized_values.append(realized)
            if fees is None or fees < ZERO or funding is None:
                costs_complete = False
            else:
                fee_values.append(fees)
                funding_values.append(funding)
            trades = performance.get("trades")
            if isinstance(trades, int) and not isinstance(trades, bool) and trades >= 0:
                trade_counts.append(trades)
            else:
                trade_counts.append(-1)

        raw_count = bot.get("open_positions")
        if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
            open_count_complete = False
            mtm_complete = False
            marks_fresh = False
            continue
        count = raw_count
        open_positions += count
        if count == 0:
            continue

        mtm = bot.get("mark_to_market")
        value = _decimal(mtm.get("unrealized_net_pnl")) if isinstance(mtm, Mapping) else None
        mtm_count = mtm.get("open_count") if isinstance(mtm, Mapping) else None
        if (value is None or isinstance(mtm_count, bool) or not isinstance(mtm_count, int)
                or mtm_count != count or mtm.get("marks_fresh") is not True):
            mtm_complete = False
            marks_fresh = False
        else:
            mtm_values.append(value)

    fleet = fleet_summary if isinstance(fleet_summary, Mapping) else {}
    fleet_integrity_ok = fleet.get("integrity_status", "OK") == "OK"
    if not fleet_integrity_ok:
        capital_complete = realized_complete = costs_complete = False
        mtm_complete = open_count_complete = False
        marks_fresh = False

    capital_total = sum(capital_values, ZERO) if capital_complete else None
    realized_total = sum(realized_values, ZERO) if realized_complete else None
    fees_total = sum(fee_values, ZERO) if costs_complete else None
    funding_total = sum(funding_values, ZERO) if costs_complete else None
    open_mtm_total = (sum(mtm_values, ZERO) if mtm_complete and open_count_complete else None)
    if not open_count_complete:
        open_positions = None
    combined = (realized_total + open_mtm_total
                if realized_total is not None and open_mtm_total is not None else None)

    if not realized_complete or not open_count_complete:
        status = "INCOMPLETE_LEDGER"
    elif open_positions and not marks_fresh:
        status = "STALE_OR_MISSING_MARKS"
    elif not costs_complete:
        status = "INCOMPLETE_COST_DATA"
    else:
        status = "AVAILABLE_NOT_VALIDATED"

    fleet_trades = fleet.get("trades")
    fleet_wins = fleet.get("wins")
    fleet_losses = fleet.get("losses")
    counts_valid = (
        isinstance(fleet_trades, int) and not isinstance(fleet_trades, bool) and fleet_trades >= 0
        and isinstance(fleet_wins, int) and not isinstance(fleet_wins, bool) and fleet_wins >= 0
        and isinstance(fleet_losses, int) and not isinstance(fleet_losses, bool) and fleet_losses >= 0
        and fleet_wins + fleet_losses <= fleet_trades
        and fleet_integrity_ok
    )
    win_rate = _decimal(fleet.get("win_rate")) if counts_valid else None
    expectancy = _decimal(fleet.get("expectancy")) if counts_valid else None
    profit_factor = _decimal(fleet.get("profit_factor")) if counts_valid else None
    max_dd = _decimal(fleet.get("max_drawdown_abs")) if counts_valid else None
    max_dd_pct = _decimal(fleet.get("max_drawdown_pct_of_peak")) if counts_valid else None
    if profit_factor is not None:
        pf_status = "AVAILABLE"
    elif counts_valid and fleet_trades > 0 and fleet_wins > 0 and fleet_losses == 0:
        pf_status = "NO_LOSSES_IN_SAMPLE"
    elif counts_valid and fleet_trades == 0:
        pf_status = "NO_CLOSED_TRADES"
    else:
        pf_status = "UNAVAILABLE"

    return {
        "status": "INCOMPLETE_LEDGER" if not fleet_integrity_ok else status,
        "ledger_integrity": "OK" if fleet_integrity_ok else str(fleet.get("integrity_status")),
        "bot_count": len(rows),
        "open_positions": open_positions,
        "allocated_capital": str(capital_total) if capital_total is not None else None,
        "realized_net_pnl": str(realized_total) if realized_total is not None else None,
        "open_mtm_net_pnl": str(open_mtm_total) if open_mtm_total is not None else None,
        "combined_pnl_before_open_exit_costs": str(combined) if combined is not None else None,
        "fees_paid": str(fees_total) if fees_total is not None else None,
        "funding_paid_net": str(funding_total) if funding_total is not None else None,
        "closed_trades": fleet_trades if counts_valid else (
            sum(trade_counts) if not isinstance(fleet_summary, Mapping)
            and trade_counts and all(x >= 0 for x in trade_counts) else None
        ),
        "wins": fleet_wins if counts_valid else None,
        "losses": fleet_losses if counts_valid else None,
        "win_rate": str(win_rate) if win_rate is not None else None,
        "expectancy_per_trade": str(expectancy) if expectancy is not None else None,
        "profit_factor": str(profit_factor) if profit_factor is not None else None,
        "profit_factor_status": pf_status,
        "max_drawdown_abs": str(max_dd) if max_dd is not None else None,
        "max_drawdown_pct_of_peak": str(max_dd_pct) if max_dd_pct is not None else None,
        "risk_adjusted_metrics": "UNAVAILABLE_NO_RETURN_TIME_SERIES",
        "marks_fresh": marks_fresh if open_positions else True,
        "open_mtm_cost_basis": "entry_fee_and_accrued_funding_deducted; estimated_exit_fee_and_slippage_not_reserved",
        "realized_cost_basis": "fees_and_funding_deducted; adverse_slippage_embedded_in_fill_prices",
        "profitability_validation": "NOT_VALIDATED",
        "live_trading_enabled": False,
    }
