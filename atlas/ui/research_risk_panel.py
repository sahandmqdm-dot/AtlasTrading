"""Streamlit presentation for the advisory Atlas Research Risk Orchestrator."""
from __future__ import annotations

import streamlit as st

from atlas.research.risk_orchestrator import orchestrate_research_risk
from atlas.research.paper_ledger_snapshot import read_paper_ledger_snapshot
from atlas.research.paper_equity import calculate_paper_equity


_SESSION_KEYS = {
    'fleet': 'atlas_research_fleet_report',
    'protection': 'atlas_capital_protection_report',
    'correlation': 'atlas_research_correlation_report',
    'stress': 'atlas_research_stress_report',
}



def render_research_risk_panel() -> dict | None:
    """Render current session reports only; never synthesizes trading data."""
    st.markdown('<div class="panel-title">11 / Atlas unified research risk</div>', unsafe_allow_html=True)
    capital_reference = st.number_input(
        'Paper starting capital reference (0 = not set)', min_value=0.0, value=0.0, step=100.0,
        key='atlas_paper_starting_capital_reference', help='Optional reference only. This does not change trade sizing or account balances.'
    )
    paper = read_paper_ledger_snapshot(starting_equity=capital_reference if capital_reference > 0 else None)
    # Share the report created by Paper Trading; do not fetch a second mark snapshot.
    equity_report = st.session_state.get('atlas_paper_equity_report')
    if capital_reference > 0 and isinstance(equity_report, dict):
        if equity_report.get('starting_equity_reference') == float(capital_reference):
            if equity_report.get('status') == 'AVAILABLE':
                st.markdown('**Shared Paper Mark-to-Market Equity**')
                x, y, z = st.columns(3)
                x.metric('Estimated equity', f"{equity_report['equity_estimate']:.4f}")
                y.metric('Net unrealized PnL', f"{equity_report['unrealized_net_pnl_estimated']:+.4f}")
                z.metric('Gross open exposure', f"{equity_report['gross_open_exposure']:.4f}")
                st.caption(f"Shared Paper Trading snapshot | Mark status: {equity_report.get('mark_collection_status', 'unknown')} | Provider: {', '.join(equity_report.get('mark_provider_priority', []))}")
                st.caption(equity_report.get('scope', 'Estimate only; funding/slippage/external cash flows may be excluded.'))
            else:
                st.warning(f"Shared mark-to-market report unavailable: {equity_report.get('reason', 'unknown')}")
        else:
            st.info('Paper Equity reference differs. Refresh equity in Paper Trading using the same capital reference.')
    elif capital_reference > 0:
        st.info('No shared Paper Equity snapshot yet. Use REFRESH PAPER EQUITY in the Paper Trading panel.')
    st.markdown('**Paper ledger snapshot (read-only)**')
    if paper.get('status') == 'AVAILABLE':
        a, b, c, d = st.columns(4)
        a.metric('Closed paper trades', paper['closed_trades'])
        b.metric('Open paper positions', paper['open_positions'])
        c.metric('Realized PnL', f"{paper['realized_pnl']:.4f}")
        d.metric('Win rate', f"{paper['win_rate_pct']:.2f}%" if paper['win_rate_pct'] is not None else 'N/A')
        e, f, g = st.columns(3)
        e.metric('Max realized drawdown (abs)', f"{paper['max_drawdown_realized_abs']:.4f}")
        f.metric('Worst daily realized PnL', f"{paper['worst_daily_realized_pnl']:.4f}")
        g.metric('Loss streak (current / max)', f"{paper['current_consecutive_losses']} / {paper['max_consecutive_losses']}")
        if capital_reference > 0:
            h, i = st.columns(2)
            h.metric('Max DD % (realized-only equity)', f"{paper['max_drawdown_pct_on_realized_equity']:.2f}%")
            worst_day_pct = min(paper['daily_realized_loss_pct_on_starting_equity'].values(), default=0.0)
            i.metric('Worst daily realized %', f"{worst_day_pct:.2f}%")
            st.caption('Percentages use your manually supplied starting-capital reference; open-position mark-to-market is excluded.')
            with st.expander('Daily realized PnL'):
                st.dataframe([{'date': day, 'realized_pnl': pnl, 'realized_pct_of_starting_capital': paper['daily_realized_loss_pct_on_starting_equity'].get(day)} for day, pnl in paper['daily_realized_pnl'].items()], use_container_width=True, hide_index=True)
        else:
            st.caption(f"Fees: {paper['fees']:.4f}. Realized PnL curve only. Percent drawdown and daily loss percent are withheld until starting capital is provided; open-position mark-to-market is excluded.")
        with st.expander('Realized PnL curve (closed trades)'):
            if paper['realized_pnl_curve']:
                st.dataframe(paper['realized_pnl_curve'], use_container_width=True, hide_index=True)
            else:
                st.caption('No closed trades yet.')
    else:
        st.caption(paper.get('reason', 'Paper ledger metrics unavailable.'))
    fleet = st.session_state.get(_SESSION_KEYS['fleet'])
    protection = st.session_state.get(_SESSION_KEYS['protection'])
    correlation = st.session_state.get(_SESSION_KEYS['correlation'])
    stress = st.session_state.get(_SESSION_KEYS['stress'])
    if fleet is None or protection is None:
        st.info('Unified research risk is waiting for actual Strategy Fleet and Capital Protection reports. No report is fabricated.')
        st.caption('Advisory only | Live execution disabled')
        return None
    try:
        report = orchestrate_research_risk(
            fleet_report=fleet,
            capital_protection_report=protection,
            correlation_report=correlation,
            stress_report=stress,
        )
    except (ValueError, TypeError, KeyError) as exc:
        st.error(f'Unified risk report invalid; fail-closed: {exc}')
        return {'status': 'INVALID_REPORT', 'execution_enabled': False, 'advisory_only': True}
    status = report['status']
    if status == 'RESEARCH_CLEAR':
        st.success(status)
    elif status in {'STOP_RESEARCH_ALLOCATION', 'INSUFFICIENT_DATA', 'INVALID_REPORT'}:
        st.error(status)
    else:
        st.warning(status)
    c1, c2, c3 = st.columns(3)
    c1.metric('Ranked strategies', report['ranked_strategy_count'])
    c2.metric('Capital protection', report['capital_protection_status'])
    c3.metric('Stress loss', f"{report['stress_loss_pct']:.2f}%" if report['stress_loss_pct'] is not None else 'Unavailable')
    for reason in report['reasons']:
        st.error(reason)
    for warning in report['warnings']:
        st.warning(warning)
    for note in report.get('informational', []):
        st.caption(note)
    st.caption('Research advisory only. This report is not an order authorization or an operational kill switch.')
    return report
