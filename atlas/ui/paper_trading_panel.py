from __future__ import annotations

from datetime import UTC, datetime
from math import isfinite

import streamlit as st

from atlas.execution.paper import PaperTradingEngine
from atlas.research.paper_equity import calculate_paper_equity
from atlas.research.paper_mark_collector import collect_paper_mark_snapshots
from atlas.operations.friday import (
    build_research_workflow,
    build_trade_memory,
    summarize_attribution,
    summarize_trade_journal,
    unavailable_macro_snapshot,
)
from atlas.trading.futures_risk import FuturesRiskReport
from atlas.trading.kill_switch import PersistentKillSwitch
from atlas.trading.ledger import PaperLedger
from atlas.trading.models import Direction, PositionAction, RiskParameters
from atlas.ui.timezone import format_tehran


def _normalized_symbol(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().upper().replace("/", "").replace("-", "").removesuffix("SWAP")


def paper_entry_gate(
    scan,
    risk_report,
    mark_data,
    *,
    chief_decision=None,
    kill_switch: PersistentKillSwitch | None = None,
) -> tuple[bool, str]:
    if (kill_switch or PersistentKillSwitch()).is_tripped():
        return False, "Kill switch is tripped; all new paper entries are paused"
    if scan is None or not getattr(scan, "data_quality", None) or not scan.data_quality.allowed:
        return False, "Market data quality gate failed"
    signal = getattr(scan, "directional_signal", None)
    signal_direction = getattr(signal, "direction", None)
    if (
        chief_decision is None
        or getattr(chief_decision, "status", None) != "PAPER_CANDIDATE"
        or signal_direction not in (Direction.LONG, Direction.SHORT)
        or getattr(chief_decision, "direction", None) != signal_direction.value
        or _normalized_symbol(getattr(chief_decision, "symbol", None))
        != _normalized_symbol(scan.symbol)
        or getattr(chief_decision, "timeframe", None) != getattr(scan, "timeframe", None)
    ):
        return False, "Atlas Chief Intelligence has not approved a matching paper candidate"
    expires_at = getattr(chief_decision, "expires_at", None)
    if (
        not isinstance(expires_at, datetime)
        or expires_at.tzinfo is None
        or expires_at.utcoffset() is None
        or (expires_at - datetime.now(UTC)).total_seconds() <= 0
    ):
        return False, "Atlas Chief Intelligence candidate is expired or has no valid expiry"
    for chief_level, signal_level in (
        (getattr(chief_decision, "entry", None), getattr(signal, "entry_price", None)),
        (getattr(chief_decision, "stop_loss", None), getattr(signal, "stop_loss", None)),
        (getattr(chief_decision, "take_profit", None), getattr(signal, "take_profit", None)),
    ):
        try:
            left, right = float(chief_level), float(signal_level)
        except (TypeError, ValueError, OverflowError):
            return False, "Atlas Chief Intelligence levels are malformed"
        if (
            not isfinite(left)
            or not isfinite(right)
            or abs(left - right) > max(1e-9, abs(right) * 1e-8)
        ):
            return False, "Atlas Chief Intelligence levels do not match the current signal"
    signal = scan.directional_signal
    if signal.direction not in (Direction.LONG, Direction.SHORT):
        return False, "No directional signal"
    decision = scan.final_decision
    if decision is None or decision.status != "DECIDED" or decision.side != signal.direction.value:
        return False, "Independent adjudicator did not confirm the same direction"
    if not isinstance(risk_report, FuturesRiskReport) or not risk_report.allowed:
        return False, "Fresh mark-price/tier risk report missing or rejected"
    if risk_report.direction != signal.direction or _normalized_symbol(
        risk_report.symbol
    ) != _normalized_symbol(scan.symbol):
        return False, "Risk report direction or symbol mismatch"
    tier_time = risk_report.tier_fetched_at
    if (
        not isinstance(tier_time, datetime)
        or tier_time.tzinfo is None
        or tier_time.utcoffset() is None
    ):
        return False, "Exchange risk-tier fetch timestamp is missing or invalid"
    tier_age = (datetime.now(UTC) - tier_time).total_seconds()
    if tier_age < -5 or tier_age > risk_report.max_tier_age_seconds:
        return False, "Exchange risk-tier snapshot is stale or future-dated"
    if not isinstance(mark_data, dict) or _normalized_symbol(
        mark_data.get("symbol")
    ) != _normalized_symbol(scan.symbol):
        return False, "Mark-price instrument mismatch"
    try:
        mark = float(mark_data["mark_price"])
        timestamp = datetime.fromisoformat(str(mark_data["timestamp"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False, "Mark-price data is malformed"
    if not isfinite(mark) or mark <= 0 or timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return False, "Mark-price data is invalid"
    if (
        risk_report.mark_price is None
        or not isfinite(float(risk_report.mark_price))
        or abs(mark - float(risk_report.mark_price)) > max(1e-9, mark * 1e-8)
        or risk_report.mark_fetched_at != timestamp
    ):
        return False, "Risk report does not match the current mark snapshot"
    age = (datetime.now(UTC) - timestamp).total_seconds()
    if age < -5 or age > risk_report.max_mark_age_seconds:
        return False, "Mark-price snapshot is stale or future-dated"
    return True, "Paper entry gates passed"


def _get_ledger() -> PaperLedger:
    ledger = st.session_state.get("atlas_paper_ledger")
    if not isinstance(ledger, PaperLedger):
        ledger = PaperLedger("runtime/paper_ledger.sqlite3", RiskParameters())
        st.session_state["atlas_paper_ledger"] = ledger
    return ledger


def _get_kill_switch() -> PersistentKillSwitch:
    switch = st.session_state.get("atlas_kill_switch")
    if not isinstance(switch, PersistentKillSwitch):
        switch = PersistentKillSwitch("runtime/kill_switch.sqlite3")
        st.session_state["atlas_kill_switch"] = switch
    return switch


class _CallbackMarkProvider:
    """Narrow adapter for the currently configured public exchange mark fetcher."""

    name = "okx"

    def __init__(self, fetcher):
        self._fetcher = fetcher

    def fetch_mark_price(self, symbol: str):
        return self._fetcher(symbol)


def render_paper_trading_panel(
    *,
    scan,
    current_symbol: str,
    mark_data,
    risk_report,
    candles,
    chief_decision=None,
    monitor_enabled: bool = False,
    mark_fetcher=None,
) -> None:
    st.markdown(
        '<div class="panel-title">10 / PAPER TRADING | SIMULATION ONLY</div>',
        unsafe_allow_html=True,
    )
    st.caption(
        "SQLite paper ledger only. No exchange order client, wallet, API credentials "
        "or live orders. "
        "Stops/targets are evaluated only when the dashboard runs a fresh scan."
    )
    kill_switch = _get_kill_switch()
    switch_state = kill_switch.state()
    switch_cols = st.columns([2, 1, 1])
    switch_cols[0].metric("PAPER KILL SWITCH", "TRIPPED" if switch_state.tripped else "ARMED")
    if switch_state.tripped:
        st.error(f"New paper entries paused: {switch_state.reason}")
        confirm_reset = st.checkbox(
            "I explicitly authorize resetting the paper kill switch",
            key="atlas_kill_switch_reset_confirm",
        )
        if switch_cols[1].button("RESET KILL SWITCH", disabled=not confirm_reset):
            kill_switch.reset(confirmed=True)
            st.session_state["atlas_kill_switch_reset_confirm"] = False
            st.rerun()
    elif switch_cols[1].button("TRIP KILL SWITCH", type="primary"):
        kill_switch.trip("Manual emergency stop from dashboard")
        st.rerun()
    if switch_state.changed_at:
        switch_cols[2].caption(f"Changed: {format_tehran(switch_state.changed_at)}")
    ledger = _get_ledger()
    engine = PaperTradingEngine(ledger, kill_switch=kill_switch)
    symbol = scan.symbol if scan is not None and scan.symbol == current_symbol else current_symbol
    position = ledger.get_open_position(symbol) if symbol else None
    mark_matches = mark_data is not None and _normalized_symbol(
        mark_data.get("symbol")
    ) == _normalized_symbol(symbol)

    if monitor_enabled and position and mark_matches:
        try:
            timestamp = datetime.fromisoformat(str(mark_data["timestamp"]))
            latest = candles[-1] if candles and scan and scan.symbol == symbol else None
            outcome = engine.monitor_position(
                symbol,
                mark_price=float(mark_data["mark_price"]),
                mark_fetched_at=timestamp,
                candle_open=float(latest.open) if latest else None,
                candle_high=float(latest.high) if latest else None,
                candle_low=float(latest.low) if latest else None,
                candle_timestamp=latest.timestamp if latest else None,
                max_mark_age_seconds=30,
            )
            if outcome.action in (PositionAction.CLOSE_LONG, PositionAction.CLOSE_SHORT):
                st.success(f"Paper exit: {outcome.reason} | fill {outcome.fill_price:.6g}")
                position = None
            elif outcome.action == PositionAction.BLOCKED:
                st.warning(outcome.reason)
        except (KeyError, TypeError, ValueError, OverflowError) as monitor_error:
            st.warning(f"Paper stop/target monitor unavailable: {monitor_error}")

    summary = ledger.summary()
    summary_cols = st.columns(4)
    summary_cols[0].metric("Closed paper trades", summary["closed_trades"])
    summary_cols[1].metric("Paper win rate", f"{summary['win_rate'] * 100:.1f}%")
    summary_cols[2].metric("Realized paper PnL", f"{summary['realized_pnl']:+.4f}")
    summary_cols[3].metric("Paper fees", f"{summary['fees']:.4f}")

    # Mark-to-market equity is deliberately separate from fixed per-trade notional.
    st.markdown("#### PAPER EQUITY / MARK-TO-MARKET")
    starting_equity = st.number_input(
        "Starting paper equity reference (quote currency)",
        min_value=0.0,
        value=0.0,
        step=100.0,
        key="atlas_paper_starting_equity",
        help="Enter the simulated account's starting capital. Zero means unknown; trade notional is not used as a substitute.",
    )
    equity_action_col, equity_status_col = st.columns([1, 2])
    refresh_equity = equity_action_col.button(
        "REFRESH PAPER EQUITY",
        key="atlas_refresh_paper_equity",
        disabled=starting_equity <= 0,
    )
    if starting_equity <= 0:
        equity_status_col.caption("Equity estimate is disabled until a starting-capital reference is entered.")
    if refresh_equity:
        try:
            if ledger.database_path == ":memory:":
                raise ValueError("Read-only equity analytics require a file-backed paper ledger")
            open_symbols = sorted({position.symbol for position in ledger.open_positions()})
            providers = list(mark_providers or [])
            if not providers and mark_fetcher is not None:
                providers = [_CallbackMarkProvider(mark_fetcher)]
            if open_symbols and not providers:
                raise ValueError("Configured public mark-price providers are unavailable")
            if open_symbols:
                collection = collect_paper_mark_snapshots(
                    open_symbols,
                    providers,
                    max_age_seconds=30,
                )
                marks = collection["marks"]
            else:
                collection = {
                    "status": "AVAILABLE",
                    "marks": {},
                    "requested_symbols": 0,
                    "available_symbols": 0,
                    "provider_priority": [getattr(provider, "name", "unknown") for provider in providers],
                }
                marks = {}
            report = calculate_paper_equity(
                ledger.database_path,
                starting_equity=float(starting_equity),
                marks=marks,
                fee_rate=ledger.parameters.fee_rate,
                max_mark_age_seconds=30,
            )
            report["mark_collection_status"] = collection["status"]
            report["mark_provider_priority"] = collection["provider_priority"]
            report["starting_equity_reference"] = float(starting_equity)
            st.session_state["atlas_paper_equity_report"] = report
        except Exception as equity_error:
            st.session_state["atlas_paper_equity_report"] = {
                "status": "UNAVAILABLE",
                "reason": f"{type(equity_error).__name__}: {equity_error}",
                "advisory_only": True,
                "execution_enabled": False,
                "starting_equity_reference": float(starting_equity),
            }
    equity_report = st.session_state.get("atlas_paper_equity_report")
    if equity_report and equity_report.get("starting_equity_reference") != float(starting_equity):
        st.warning("Starting-equity reference changed. Refresh the estimate to recalculate.")
    elif equity_report:
        if equity_report.get("status") == "AVAILABLE":
            equity_cols = st.columns(4)
            equity_cols[0].metric("Estimated paper equity", f"{equity_report['equity_estimate']:,.4f}")
            equity_cols[1].metric("Realized net PnL", f"{equity_report['realized_net_pnl']:+,.4f}")
            equity_cols[2].metric("Estimated unrealized net PnL", f"{equity_report['unrealized_net_pnl_estimated']:+,.4f}")
            equity_cols[3].metric("Gross open exposure", f"{equity_report['gross_open_exposure']:,.4f}")
            st.caption(
                f"Return {equity_report['return_pct']:+.3f}% | Open positions {equity_report['open_positions']} | "
                f"Mark status {equity_report.get('mark_collection_status', 'AVAILABLE')} | "
                f"Provider {', '.join(equity_report.get('mark_provider_priority', [])) or 'none'}."
            )
            st.dataframe(equity_report["positions"], hide_index=True, width="stretch")
            st.caption(
                "Estimate only: closed net PnL plus open mark-to-market PnL after estimated round-trip fees. "
                "Funding, slippage, liquidation costs and external cash flows are excluded. No wallet equity is read."
            )
        else:
            unavailable_reason = equity_report.get("reason") or equity_report.get("status", "UNKNOWN")
            st.warning(f"Paper equity unavailable: {unavailable_reason}")
    st.caption("This is an advisory paper-ledger estimate. It does not authorize or submit orders.")

    # FRIDAY: deterministic workflow planner and read-only trade-memory analytics.
    st.markdown("#### FRIDAY / TASK ORCHESTRATOR")
    validation_report = st.session_state.get("atlas_validation_report")
    validation_key = st.session_state.get("atlas_validation_key")
    validation_is_current = bool(
        validation_report is not None
        and validation_key
        and validation_key[:2]
        == (
            symbol,
            scan.timeframe if scan is not None and scan.symbol == symbol else "unknown",
        )
    )
    workflow = build_research_workflow(
        symbol=symbol or "UNSELECTED",
        timeframe=scan.timeframe if scan is not None and scan.symbol == symbol else "unknown",
        has_market_data=bool(
            scan is not None and scan.symbol == symbol and scan.data_quality.allowed
        ),
        has_specialist_consensus=bool(
            scan is not None
            and scan.symbol == symbol
            and len(scan.agent_results) == 15
            and scan.final_decision is not None
        ),
        has_risk_report=bool(
            isinstance(risk_report, FuturesRiskReport)
            and risk_report.allowed
            and risk_report.symbol
            and _normalized_symbol(risk_report.symbol) == _normalized_symbol(symbol)
        ),
        has_validation=validation_is_current,
        kill_switch_tripped=switch_state.tripped,
    )
    st.dataframe(
        [
            {
                "Task": task.title,
                "Status": task.status.value,
                "Reason": task.reason,
                "Dependencies": ", ".join(task.requires),
            }
            for task in workflow.tasks
        ],
        width="stretch",
        hide_index=True,
    )
    st.caption(
        "Workflow planning is deterministic and advisory. READY means prerequisites are present, "
        "not that a trade is authorized or executed."
    )

    st.markdown("#### NEWS & MACRO / EVENT RISK")
    macro_snapshot = unavailable_macro_snapshot()
    macro_cols = st.columns(2)
    macro_cols[0].metric("Economic calendar", macro_snapshot.status)
    macro_cols[1].metric("Verified events", len(macro_snapshot.events))
    st.info(
        f"{macro_snapshot.detail} Atlas will not invent event times, impact levels, "
        "or market reactions. Connect a verified calendar provider before using event-aware gates."
    )

    st.markdown("#### TRADE JOURNAL / PERFORMANCE MEMORY")
    closed_history = ledger.history(limit=1000)
    journal = summarize_trade_journal(
        closed_history,
        starting_equity=ledger.parameters.fixed_quote_notional,
    )
    trade_memory = build_trade_memory(closed_history)
    journal_cols = st.columns(5)
    journal_cols[0].metric("Closed sample", journal.closed_trades)
    journal_cols[1].metric("Expectancy / trade", f"{journal.expectancy:+.4f}")
    journal_cols[2].metric(
        "Profit factor", f"{journal.profit_factor:.2f}" if isfinite(journal.profit_factor) else "∞"
    )
    journal_cols[3].metric("Journal max DD", f"{journal.max_drawdown_pct:.2f}%")
    journal_cols[4].metric("Average net win", f"{journal.average_win:+.4f}")
    if journal.closed_trades:
        st.caption(
            f"Win rate {journal.win_rate:.1%} | Average net loss {journal.average_loss:+.4f} | "
            f"Net PnL {journal.net_pnl:+.4f} | Fees {journal.total_fees:.4f}. "
            "Statistics are descriptive, not predictive; sample size and regime drift matter."
        )
        display_history = ledger.history(limit=100)
        for history_row in display_history:
            for field, value in tuple(history_row.items()):
                if isinstance(value, str) and (field.endswith("_at") or "timestamp" in field):
                    try:
                        history_row[field] = format_tehran(value)
                    except ValueError:
                        # Preserve non-ISO metadata; never reinterpret naive timestamps.
                        pass
        st.dataframe(
            display_history,
            width="stretch",
            hide_index=True,
        )
    else:
        st.info(
            "The paper journal has no closed trades yet; performance statistics are unavailable."
        )

    st.markdown("#### TRADE MEMORY / BREAKDOWN")
    memory_cols = st.columns(3)
    for col, title, buckets in (
        (memory_cols[0], "By symbol", trade_memory.by_symbol),
        (memory_cols[1], "By timeframe", trade_memory.by_timeframe),
        (memory_cols[2], "By direction", trade_memory.by_direction),
    ):
        with col:
            st.caption(title)
            if buckets:
                st.dataframe(
                    [
                        {
                            "Key": bucket.key,
                            "Trades": bucket.closed_trades,
                            "Win %": f"{bucket.win_rate:.1%}",
                            "Net PnL": f"{bucket.net_pnl:+.4f}",
                            "Expectancy": f"{bucket.expectancy:+.4f}",
                            "Fees": f"{bucket.total_fees:.4f}",
                            "PF": f"{bucket.profit_factor:.2f}"
                            if isfinite(bucket.profit_factor)
                            else "∞",
                        }
                        for bucket in buckets
                    ],
                    width="stretch",
                    hide_index=True,
                )
            else:
                st.caption("No closed-trade sample.")
    st.caption(trade_memory.attribution_scope)

    st.markdown("#### ATTRIBUTION / VERIFIED CLOSED OUTCOMES")
    attributed_rows = ledger.attribution_history(limit=1000)
    attribution_buckets = summarize_attribution(attributed_rows)
    if attribution_buckets:
        st.dataframe(
            [
                {
                    "Type": bucket.category,
                    "Name": bucket.key,
                    "N": bucket.closed_trades,
                    "Win %": f"{bucket.win_rate:.1%}",
                    "Net PnL": f"{bucket.net_pnl:+.4f}",
                    "Expectancy": f"{bucket.expectancy:+.4f}",
                    "PF": f"{bucket.profit_factor:.2f}" if isfinite(bucket.profit_factor) else "∞",
                }
                for bucket in attribution_buckets
            ],
            width="stretch",
            hide_index=True,
        )
        st.caption(
            "Outcomes are linked to entry-time snapshots. Specialist attribution is "
            "directional-vote participation, not causal credit. Small samples are not reliable."
        )
    else:
        st.info(
            "No closed attributed trades yet. Existing ledger rows are preserved; "
            "they remain unattributed."
        )

    positions = ledger.open_positions()
    if positions:
        st.dataframe(
            [
                {
                    "Symbol": item.symbol,
                    "Direction": item.direction.value,
                    "Qty": item.quantity,
                    "Entry": item.entry_price,
                    "Stop": item.stop_loss,
                    "Target": item.take_profit,
                    "Opened (Tehran)": format_tehran(item.opened_at),
                }
                for item in positions
            ],
            hide_index=True,
            width="stretch",
        )
    else:
        st.info("No open paper positions.")

    position = ledger.get_open_position(symbol) if symbol else None
    if position:
        st.warning(
            f"Open PAPER {position.direction.value} {position.symbol} | "
            f"entry {position.entry_price:.6g} | SL {position.stop_loss:.6g} | "
            f"TP {position.take_profit:.6g}"
        )
        mark_is_fresh = False
        if mark_matches:
            try:
                mark_timestamp = datetime.fromisoformat(str(mark_data["timestamp"]))
                mark_age = (datetime.now(UTC) - mark_timestamp).total_seconds()
                mark_is_fresh = (
                    mark_timestamp.tzinfo is not None
                    and mark_timestamp.utcoffset() is not None
                    and -5 <= mark_age <= 30
                )
            except (TypeError, ValueError):
                mark_is_fresh = False
        reference_price = (
            float(mark_data["mark_price"])
            if mark_matches and mark_is_fresh
            else float(scan.latest_price)
            if scan is not None and scan.symbol == symbol
            else None
        )
        if reference_price is None or not isfinite(reference_price) or reference_price <= 0:
            st.error("Manual paper close requires a valid price reference.")
        else:
            price_source = (
                "fresh mark price" if mark_matches and mark_is_fresh else "last scan candle close"
            )
            if mark_matches and not mark_is_fresh:
                st.warning(
                    "Mark price is stale; manual paper close will use the last scan close instead."
                )
            if st.button(
                f"CLOSE PAPER {position.direction.value} | {price_source}",
                key=f"paper_close_{symbol}",
            ):
                slip = ledger.parameters.slippage_rate
                fill = reference_price * (
                    1 - slip if position.direction == Direction.LONG else 1 + slip
                )
                closed = ledger.close_position(symbol, exit_price=fill, timestamp=datetime.now(UTC))
                st.success(
                    f"Paper close recorded | PnL {closed['pnl']:+.4f} | fees {closed['fees']:.4f}"
                )
                st.rerun()
    elif scan is not None and scan.symbol == current_symbol:
        allowed, gate_reason = paper_entry_gate(
            scan,
            risk_report,
            mark_data,
            chief_decision=chief_decision,
            kill_switch=kill_switch,
        )
        if allowed:
            label = f"OPEN PAPER {scan.directional_signal.direction.value} | SIMULATION ONLY"
            if st.button(label, type="primary", key=f"paper_open_{symbol}"):
                execution = engine.process_futures(
                    scan.directional_signal,
                    current_price=float(scan.latest_price),
                    mark_price=float(mark_data["mark_price"]),
                    risk_report=risk_report,
                )
                if execution.action in (PositionAction.OPEN_LONG, PositionAction.OPEN_SHORT):
                    # Entry-time attribution snapshot: immutable, JSON-safe, no future data.
                    if execution.opened_position_id is not None:
                        scenario = scan.scenarios
                        decision = scan.final_decision
                        attribution_snapshot = {
                            "schema_version": 1,
                            "captured_at": scan.latest_timestamp.isoformat(),
                            "symbol": scan.symbol,
                            "timeframe": scan.timeframe,
                            "source": scan.source,
                            "entry_price_reference": float(scan.latest_price),
                            "market_context": dict(scan.context),
                            "market_regime": scan.context.get("regime_detail", "UNKNOWN"),
                            "volatility_regime": scan.context.get("volatility_regime", "UNKNOWN"),
                            "strategy_candidate": (
                                scenario.candidate.value
                                if scenario and scenario.candidate
                                else None
                            ),
                            "strategy_status": scenario.setup_status
                            if scenario
                            else "NOT_EVALUATED",
                            "specialists": [
                                {
                                    "agent": result.agent,
                                    "side": result.side.value,
                                    "score": float(result.score),
                                    "eligible": bool(result.eligible),
                                    "veto": bool(result.veto),
                                    "reasons": list(result.reasons),
                                }
                                for result in scan.agent_results
                            ],
                            "adjudicator": {
                                "status": decision.status if decision else "UNKNOWN",
                                "side": decision.side if decision else None,
                                "reasoning": list(decision.reasoning) if decision else ["UNKNOWN"],
                            },
                            "chief_intelligence": {
                                "status": chief_decision.status if chief_decision else "UNKNOWN",
                                "recommendation": chief_decision.recommendation
                                if chief_decision
                                else "NO_TRADE",
                                "direction": chief_decision.direction if chief_decision else None,
                                "evidence_strength_score": (
                                    chief_decision.evidence_strength_score
                                    if chief_decision
                                    else 0.0
                                ),
                                "reward_risk_net_estimate": (
                                    chief_decision.reward_risk_net_estimate
                                    if chief_decision
                                    else None
                                ),
                                "execution_authorization": "NONE",
                                "blockers": list(chief_decision.blockers)
                                if chief_decision
                                else ["Chief Intelligence result missing"],
                            },
                            "signal": {
                                "direction": scan.directional_signal.direction.value,
                                "entry": float(scan.directional_signal.entry_price),
                                "stop_loss": float(scan.directional_signal.stop_loss)
                                if scan.directional_signal.stop_loss is not None
                                else None,
                                "take_profit": float(scan.directional_signal.take_profit)
                                if scan.directional_signal.take_profit is not None
                                else None,
                            },
                            "execution": {
                                "action": execution.action.value,
                                "reason": execution.reason,
                                "fill_price": float(execution.fill_price)
                                if execution.fill_price is not None
                                else None,
                                "paper_only": True,
                            },
                        }
                        ledger.record_attribution(
                            execution.opened_position_id, attribution_snapshot
                        )
                    st.success(
                        f"{execution.action.value} recorded in paper ledger at "
                        f"{execution.fill_price:.6g}"
                    )
                    st.rerun()
                else:
                    st.error(f"Paper entry blocked: {execution.reason}")
        else:
            st.caption(f"Paper entry blocked: {gate_reason}")
