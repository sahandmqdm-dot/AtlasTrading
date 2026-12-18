# ruff: noqa: E501, I001  # Generated replacement literals intentionally exceed source line limits.
from pathlib import Path
p=Path("app.py")
lines=p.read_text(encoding="utf-8").splitlines()
fix={
1: '"""Atlas Trading AI - dark multi-agent research command center."""',
63: '    page_icon="A",',
138: '    \'<div class="topbar"><div><div class="brand">ATLAS<span>.</span></div><div class="subbrand">MULTI-AGENT MARKET INTELLIGENCE</div></div>\',',
139: '    \'<div class="topmeta"><span class="dot"></span>RESEARCH SYSTEM / PAPER MODE<br>BUILD 0.1.0 | EXCHANGE-AGNOSTIC</div></div>\',',
178: '            f"Directional engine: {signal_side} | model score {decision.directional_confidence:.0%}",',
197: '            "Research readiness only - not win probability",',
202: '            f"Eligible specialist votes: LONG {decision.long_votes} | "',
203: '            f"SHORT {decision.short_votes} | HOLD {decision.hold_votes} | "',
209: '        st.markdown("**FUTURES SCENARIO LEVELS | LONG / SHORT**")',
220: '                    st.markdown(f"**LONG | {top_plans.long.status}**")',
226: '                        f"Qty {top_plans.long.quantity:.8g} | Risk {top_plans.long.risk_quote:.4f} quote | "',
230: '                    st.markdown(f"**SHORT | {top_plans.short.status}**")',
236: '                        f"Qty {top_plans.short.quantity:.8g} | Risk {top_plans.short.risk_quote:.4f} quote | "',
286: '            f"Last refresh: {st.session_state.get(\'atlas_last_scan_at\', \'N/A\')} | source: {current_scan.source}"',
289: '            f"LIVE AGENT NETWORK / ORCHESTRATION CORE | "',
290: '            f"{st.session_state.get(\'atlas_last_scan_at\', \'Awaiting timestamp\')} | "',
356: '        c.metric("Confidence", f"{latest_scan.consensus.score:.1%}" if latest_scan else "N/A")',
370: '              <div class="safety-state">ATLAS PROTECTED</div>',
407: '        t1.metric("Last price", f"{latest_scan.latest_price:,.4f}" if latest_scan else "N/A")',
445: '    m3.metric("Confidence", f"{latest_scan.consensus.score:.1%}" if latest_scan else "N/A")',
453: '        \'<div class="panel-title">10 / Live futures agent run | OKX public feed</div>\',',
497: '            "Select a USDT perpetual contract",',
500: '            format_func=lambda symbol: f"{symbol.removesuffix(\'USDT\')} / USDT Perpetual",',
609: '            f"{scan.symbol} | candle UTC: {scan.latest_timestamp.isoformat()} | source: {scan.source}"',
615: '                "Market-data quality gate: HOLD | " + "; ".join(scan.data_quality.reasons)',
647: '                    st.write("- " + item)',
651: '                    st.write("- " + item)',
694: '        st.markdown("### Trade plan | Entry / Stop-loss / Take-profit")',
727: '                f"Stop distance: {stop_pct:.3f}% | Target distance: {target_pct:.3f}% | "',
728: '                f"Risk/reward: {target_pct / stop_pct:.2f}:1 | "',
758: '        st.markdown("### Futures Strategy Engine | LONG / SHORT Scenarios")',
772: '                    f"**Setup state:** {scenarios.setup_status} | "',
795: '                        st.markdown(f"**{title} | {plan.status}**")',
805: '                            f"ATR {plan.atr:.6g} | stop distance {plan.stop_distance_pct:.3f}% | "',
806: '                            f"R/R {plan.reward_risk:.2f}:1 | notional {plan.notional:.2f} | 1x"',
1072: '            f"LONG {warning_report.long_votes} | SHORT {warning_report.short_votes} | "',
1073: '            f"HOLD {warning_report.hold_votes} | evidence weakening: "',
1161: '        st.success("ChartAnalyzer API is reachable | read-only connection.")',
1163: '        st.caption(f"Service: {settings.chartanalyzer_base_url} | {version}")',
1220: '            "Atlas research / market data",',
1260: '    \'<div class="footerline">ATLAS TRADING AI | INTELLIGENCE BEFORE EXECUTION | RESEARCH / BACKTEST / PAPER ONLY</div>\',',
}
for n,v in fix.items():
    lines[n-1]=v
p.write_text("\n".join(lines)+"\n",encoding="utf-8")
print(f"Normalized {len(fix)} damaged/unclear UI text lines.")
print("Remaining non-ASCII lines:")
for i,line in enumerate(lines,1):
    if any(ord(c)>127 for c in line):
        print(i,repr(line))
