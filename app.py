"""Atlas Trading AI — dark multi-agent research command center."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from atlas.analysis.engine import analyze_candles
from atlas.config import settings
from atlas.integrations.chartanalyzer import ChartAnalyzerClient
from atlas.market_data.bybit import BybitMarketDataError, BybitMarketDataProvider
from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider
from atlas.safety import live_execution_check
from atlas.execution_state_store import SQLiteExecutionStateStore
from atlas.ui.neural_map import render_neural_map

st.set_page_config(
    page_title="ATLAS | Trading Intelligence",
    page_icon="◈",
    layout="wide",
    initial_sidebar_state="collapsed",
)
settings.validate()
live_execution_check()

st.markdown(
    """
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=Inter:wght@400;500;600;700;800&display=swap');
:root{--bg:#050a13;--panel:#0a1422;--line:#19334a;--cyan:#42e8dc;--blue:#49a9ff;--pink:#ff5bba;--amber:#ffc66d;--text:#e5f3ff;--muted:#7793aa}
html,body,[data-testid="stAppViewContainer"]{background:radial-gradient(ellipse at 50% 30%,#10263a 0%,#07111e 42%,#040811 100%);color:var(--text);font-family:Inter,sans-serif}
[data-testid="stHeader"],[data-testid="stToolbar"],#MainMenu,footer{visibility:hidden}
.block-container{max-width:1600px;padding:1.1rem 2rem 2rem}
.topbar{display:flex;justify-content:space-between;border-bottom:1px solid #1c354a;padding:4px 0 15px;margin-bottom:18px}
.brand{font-weight:800;letter-spacing:3px;font-size:20px;color:#eafaff}.brand span{color:var(--cyan)}
.subbrand,.topmeta,.tiny,.panel-title,.eyebrow{font-family:'IBM Plex Mono',monospace}
.subbrand{font-size:10px;letter-spacing:2px;color:#6f91aa;margin-top:3px}
.topmeta{font-size:10px;color:#8ba7bc;letter-spacing:1px;text-align:right}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--amber);box-shadow:0 0 12px var(--amber);margin-right:7px}
.panel{background:linear-gradient(145deg,rgba(13,29,46,.97),rgba(6,16,28,.98));border:1px solid var(--line);border-radius:12px;padding:15px 16px;box-shadow:0 10px 35px #0005}
.panel-title{font-size:10px;font-weight:600;letter-spacing:1.8px;color:#83a9c2;text-transform:uppercase;margin-bottom:12px}
.eyebrow{font-size:10px;letter-spacing:1.5px;color:var(--cyan)}
.big{font-size:22px;font-weight:700;color:#f0f8ff;margin:6px 0}
.muted{font-size:11px;color:var(--muted);line-height:1.55}
.tiny{font-size:9px;color:#7190a8;letter-spacing:.6px}
.metric-grid{display:grid;grid-template-columns:1fr 1fr;gap:9px}
.metric{border:1px solid #1b3b50;border-radius:8px;background:#0b1b2a;padding:10px}
.metric b{display:block;color:#dffaff;font-size:16px;margin:5px 0}.metric small{font:9px 'IBM Plex Mono';color:#7798ae;letter-spacing:1px}
.pill{display:inline-block;padding:4px 8px;border:1px solid #28566a;border-radius:20px;color:var(--cyan);font:9px 'IBM Plex Mono';letter-spacing:.8px}
.warn{border-color:#795c35;color:var(--amber)}
.divider{height:1px;background:#183246;margin:12px 0}
.agent-row{display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid #142b3d;font-size:11px;color:#c5d9e8}
.agent-row:last-child{border:0}.state{font:9px 'IBM Plex Mono';color:var(--amber)}
.bar{height:5px;border-radius:8px;background:#172d40;margin:6px 0 11px;overflow:hidden}.bar i{display:block;height:100%;background:linear-gradient(90deg,#258eac,#53e8d7);border-radius:8px}
.notice{border:1px solid #765a32;background:#241d15;color:#ffd99a;padding:10px 12px;border-radius:8px;font-size:11px;line-height:1.5}
.center-stage{display:none}
.stage-head{display:flex;justify-content:space-between;padding:5px 8px 0}.stage-svg{width:100%;height:350px;display:block}
.stage-foot{display:flex;justify-content:space-around;border-top:1px solid #18364b;padding:12px 4px 3px}
.stage-foot b{display:block;text-align:center;font-size:17px;color:#eafaff}.stage-foot small{font:8px 'IBM Plex Mono';color:#7c9db4;letter-spacing:1px}
.footerline{text-align:center;font:9px 'IBM Plex Mono';color:#55748b;letter-spacing:1.4px;padding:17px 0 4px}
</style>
""",
    unsafe_allow_html=True,
)

st.markdown(
    """
<div class="topbar"><div><div class="brand">◈ ATLAS<span>.</span></div><div class="subbrand">MULTI-AGENT MARKET INTELLIGENCE</div></div>
<div class="topmeta"><span class="dot"></span>RESEARCH SYSTEM / PAPER MODE<br>BUILD 0.1.0 • EXCHANGE-AGNOSTIC</div></div>
""",
    unsafe_allow_html=True,
)

# The controller is session-scoped for this single-process Streamlit UI.
# Production deployment must move this state to an authenticated shared backend.
if "atlas_execution_controller" not in st.session_state:
    st.session_state["atlas_execution_controller"] = LiveExecutionController(
        dry_run=settings.dry_run,
        live_release_enabled=settings.live_trading_enabled,
    )
if "atlas_live_mode_request" not in st.session_state:
    st.session_state["atlas_live_mode_request"] = False
if "atlas_live_mode_applied" not in st.session_state:
    st.session_state["atlas_live_mode_applied"] = False
if "atlas_live_mode_blocker" not in st.session_state:
    st.session_state["atlas_live_mode_blocker"] = (
        "Live order routing is not released in this build."
    )

execution_controller = st.session_state["atlas_execution_controller"]
live_requested = st.toggle(
    "درخواست فعال‌سازی معاملات واقعی",
    key="atlas_live_mode_request",
    help="روشن‌کردن این گزینه فقط درخواست را ثبت می‌کند؛ فعال‌سازی واقعی تا تکمیل اتصال امن صرافی مسدود است.",
)
if live_requested != st.session_state["atlas_live_mode_applied"]:
    if live_requested:
        not_ready = LiveReadiness(
            operator_authenticated=False,
            exchange_connected=False,
            account_readable=False,
            trade_permission=False,
            withdrawals_disabled=False,
            ip_allowlisted=False,
            account_eligible=False,
            risk_engine_healthy=False,
            market_data_fresh=False,
            clock_synchronized=False,
        )
        try:
            execution_controller.arm_live(
                not_ready,
                confirmation=execution_controller.ARM_PHRASE,
            )
            st.session_state["atlas_live_mode_blocker"] = ""
        except (ExecutionBlocked, TypeError) as exc:
            st.session_state["atlas_live_mode_blocker"] = str(exc)
    else:
        execution_controller.disarm()
        st.session_state["atlas_live_mode_blocker"] = (
            "Live mode request withdrawn. Paper mode remains the active mode."
        )
    st.session_state["atlas_live_mode_applied"] = live_requested

st.markdown(
    '<div class="panel-title">11 / EXECUTION MODE CONTROL</div>',
    unsafe_allow_html=True,
)
mode_status = execution_controller.status()
mode_cols = st.columns([1, 1, 1.4, 1.4])
mode_cols[0].metric("ACTIVE MODE", mode_status.mode.value)
mode_cols[1].metric("DRY RUN", "ON" if mode_status.dry_run else "OFF")
mode_cols[2].metric("LIVE RELEASE", "LOCKED" if not mode_status.live_release_enabled else "AVAILABLE")
mode_cols[3].metric("KILL SWITCH", "LATCHED" if mode_status.kill_switch_latched else "READY")
if mode_status.mode is ExecutionMode.PAPER:
    st.success("PAPER MODE ACTIVE — هیچ سفارش واقعی ارسال نمی‌شود.")
elif mode_status.mode is ExecutionMode.HALTED:
    st.error("EMERGENCY STOP — تمام مجوزهای معلق باطل شده‌اند.")
else:
    st.warning("LIVE MODE IS NOT ENABLED.")
if live_requested and st.session_state["atlas_live_mode_blocker"]:
    st.warning(
        "درخواست حالت واقعی ثبت شد، اما موتور اجرا آن را رد کرد: "
        + st.session_state["atlas_live_mode_blocker"]
    )
st.caption(
    "Default: OFF / PAPER. خاموش‌کردن کلید درخواست حالت زنده را لغو می‌کند؛ "
    "توقف اضطراری مستقل است و برای بازنشانی به تأیید جداگانه نیاز دارد."
)
kill_col, reset_col = st.columns([1, 2])
with kill_col:
    if st.button("EMERGENCY STOP", type="secondary", use_container_width=True):
        execution_controller.emergency_stop("Dashboard emergency stop")
        st.rerun()
with reset_col:
    reset_phrase = st.text_input(
        "برای بازنشانی توقف اضطراری بنویسید: RESET EMERGENCY STOP",
        type="password",
        key="atlas_kill_reset_phrase",
    )
    if st.button(
        "Reset kill switch",
        disabled=not mode_status.kill_switch_latched,
    ):
        try:
            execution_controller.reset_kill_switch(confirmation=reset_phrase)
            st.session_state["atlas_live_mode_blocker"] = (
                "Emergency stop reset. Controller returned to disarmed/paper state."
            )
            st.rerun()
        except ExecutionBlocked as exc:
            st.error(str(exc))

left, center, right = st.columns([1.03, 1.48, 1.03], gap="medium")

with left:
    st.markdown(
        """
    <div class="panel">
      <div class="panel-title">01 / Mission control</div><div class="eyebrow">SYSTEM IDENTITY</div>
      <div class="big">Atlas Intelligence</div><div class="muted">Autonomous research orchestration across market structure, derivatives context and portfolio risk.</div>
      <div class="divider"></div><div class="metric-grid">
        <div class="metric"><small>ENVIRONMENT</small><b>DEVELOPMENT</b><span class="pill">LOCAL</span></div>
        <div class="metric"><small>EXECUTION</small><b>DRY RUN</b><span class="pill warn">NO ORDERS</span></div>
        <div class="metric"><small>DATA FEED</small><b>OKX LINEAR</b><span class="tiny">PUBLIC / ON-DEMAND</span></div>
        <div class="metric"><small>ACTIVE SCANS</small><b>ON DEMAND</b><span class="tiny">MANUAL TRIGGER</span></div>
      </div><div class="divider"></div><div class="panel-title">Operational state</div>
      <div class="agent-row"><span>Market data pipeline</span><span class="state">● OKX AVAILABLE</span></div>
      <div class="agent-row"><span>Signal generation</span><span class="state">● ON-DEMAND</span></div>
      <div class="agent-row"><span>Risk supervision</span><span class="state">● ARMED</span></div>
      <div class="agent-row"><span>Paper execution</span><span class="state">● LOCKED</span></div>
    </div><br>
    <div class="panel"><div class="panel-title">02 / Agent telemetry</div>
      <div class="agent-row"><span>Technical analysis</span><span class="state">STANDBY</span></div>
      <div class="agent-row"><span>Market health</span><span class="state">STANDBY</span></div>
      <div class="agent-row"><span>Order flow</span><span class="state">STANDBY</span></div>
      <div class="agent-row"><span>Funding & liquidation</span><span class="state">STANDBY</span></div>
      <div class="agent-row"><span>Portfolio & risk</span><span class="state">STANDBY</span></div>
      <div class="agent-row"><span>Macro & sentiment</span><span class="state">STANDBY</span></div>
      <div class="tiny">15 DETERMINISTIC SPECIALISTS RUN FROM THE LIVE SCAN PANEL BELOW.</div>
    </div>
    """,
        unsafe_allow_html=True,
    )

with center:
    st.markdown(
        """
    <div class="center-stage">
      <div class="stage-head"><span class="panel-title">03 / Neural orchestration map</span><span class="pill">15-NODE DESIGN</span></div>
      <svg class="stage-svg" viewBox="0 0 600 390" xmlns="http://www.w3.org/2000/svg">
        <defs><radialGradient id="core"><stop stop-color="#8afff0" stop-opacity=".95"/><stop offset=".4" stop-color="#38c9e9" stop-opacity=".45"/><stop offset="1" stop-color="#1b8cbf" stop-opacity="0"/></radialGradient><filter id="glow"><feGaussianBlur stdDeviation="5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter><linearGradient id="link"><stop stop-color="#277caa" stop-opacity=".15"/><stop offset=".5" stop-color="#72eaff" stop-opacity=".85"/><stop offset="1" stop-color="#277caa" stop-opacity=".15"/></linearGradient></defs>
        <g fill="none" stroke="url(#link)" stroke-width="1.5"><path d="M300 190 L300 62 M300 190 L150 115 M300 190 L450 115 M300 190 L160 270 M300 190 L440 270 M300 62 Q220 70 150 115 M300 62 Q380 70 450 115 M150 115 Q100 190 160 270 M450 115 Q500 190 440 270 M160 270 Q230 330 300 320 M440 270 Q370 330 300 320"/><path d="M300 62 Q300 20 150 115 M300 62 Q300 20 450 115 M160 270 Q300 365 440 270" stroke-dasharray="4 7"/></g>
        <g filter="url(#glow)"><circle cx="300" cy="190" r="78" fill="url(#core)"/><circle cx="300" cy="190" r="45" fill="#0c3448" stroke="#6ff8ec" stroke-width="2"/><circle cx="300" cy="190" r="34" fill="none" stroke="#54ddec" stroke-opacity=".7" stroke-dasharray="3 5"/>
        <text x="300" y="184" text-anchor="middle" fill="#eaffff" font-size="13" font-weight="700" letter-spacing="2">ATLAS</text><text x="300" y="202" text-anchor="middle" fill="#72d9eb" font-size="8" letter-spacing="1.5">ORCHESTRATOR</text>
        <g fill="#0b2b41" stroke="#54dff0" stroke-width="1.5"><circle cx="300" cy="62" r="43"/><circle cx="150" cy="115" r="43"/><circle cx="450" cy="115" r="43"/><circle cx="160" cy="270" r="43"/><circle cx="440" cy="270" r="43"/><circle cx="300" cy="320" r="38"/></g>
        <g fill="#dffaff" font-size="9" text-anchor="middle" font-weight="600"><text x="300" y="58">TECHNICAL</text><text x="300" y="71">ANALYSIS</text><text x="150" y="111">MARKET</text><text x="150" y="124">HEALTH</text><text x="450" y="111">ORDER</text><text x="450" y="124">FLOW</text><text x="160" y="266">RISK</text><text x="160" y="279">ENGINE</text><text x="440" y="266">DERIVATIVES</text><text x="440" y="279">& FUNDING</text><text x="300" y="317">PORTFOLIO</text><text x="300" y="330">INTELLIGENCE</text></g></g>
        <g fill="#719cb7" font-size="8" letter-spacing="1"><text x="300" y="12" text-anchor="middle">SIGNAL INTELLIGENCE</text><text x="300" y="382" text-anchor="middle">CONSENSUS • VETO • AUDIT • PAPER SIMULATION</text></g>
      </svg>
      <div class="stage-foot"><div><b>15</b><small>SPECIALIST AGENTS</small></div><div><b>0</b><small>ACTIVE SIGNALS</small></div><div><b>0</b><small>OPEN SIMULATIONS</small></div></div>
    </div><br>
    <div class="panel"><div class="panel-title">04 / Market intelligence feed</div>
      <div class="notice">OKX public linear-swap candles are available for on-demand live research scans. Other unsupported metrics remain blank until a verified feed is integrated.</div><div class="divider"></div>
      <div class="metric-grid"><div class="metric"><small>MARKET REGIME</small><b>UNAVAILABLE</b></div><div class="metric"><small>TOP OPPORTUNITY</small><b>—</b></div><div class="metric"><small>BTC / USDT</small><b>—</b></div><div class="metric"><small>FUNDING RATE</small><b>—</b></div></div>
    </div>
    """,
        unsafe_allow_html=True,
    )

with right:
    st.markdown(
        """
    <div class="panel"><div class="panel-title">05 / Risk command</div><div class="eyebrow">GLOBAL RISK STATUS</div><div class="big" style="color:#ffc66d">PROTECTED</div>
      <div class="muted">No orders can be submitted. Market analysis is isolated from exchange wallet balances and account equity. Paper position sizing will use a separate virtual ledger, not your real wallet.</div><div class="divider"></div>
      <div class="agent-row"><span>Live execution</span><span class="pill warn">BLOCKED</span></div><div class="agent-row"><span>Daily loss limit</span><span class="state">NOT CONFIGURED</span></div>
      <div class="agent-row"><span>Portfolio exposure</span><span class="state">NO DATA</span></div><div class="agent-row"><span>Liquidation monitor</span><span class="state">STANDBY</span></div><div class="agent-row"><span>Correlation guard</span><span class="state">STANDBY</span></div>
    </div><br>
    <div class="panel"><div class="panel-title">06 / Control thresholds</div>
      <div class="tiny">RISK PER TRADE <span style="float:right">NOT SET</span></div><div class="bar"><i style="width:0%"></i></div>
      <div class="tiny">DAILY DRAWDOWN <span style="float:right">NOT SET</span></div><div class="bar"><i style="width:0%"></i></div>
      <div class="tiny">MAX LEVERAGE <span style="float:right">NOT SET</span></div><div class="bar"><i style="width:0%"></i></div>
      <div class="tiny">PORTFOLIO HEAT <span style="float:right">NO POSITIONS</span></div><div class="bar"><i style="width:0%"></i></div><div class="divider"></div>
      <div class="panel-title">System safeguards</div><div class="agent-row"><span>Dry-run enforcement</span><span style="color:#64f0bc">ENABLED</span></div>
      <div class="agent-row"><span>Live order interface</span><span style="color:#64f0bc">ABSENT</span></div><div class="agent-row"><span>Mock-data signal gate</span><span style="color:#64f0bc">ENABLED</span></div>
      <div class="agent-row"><span>Unsupported capability gate</span><span style="color:#64f0bc">ENABLED</span></div>
    </div><br>
    <div class="panel"><div class="panel-title">07 / Provider matrix</div><div class="agent-row"><span>OKX linear swaps</span><span class="state">PUBLIC FEED</span></div><div class="agent-row"><span>Bybit</span><span class="state">HTTP 403 HERE</span></div><div class="agent-row"><span>Nobitex</span><span class="state">SPOT ONLY / PROBED</span></div><div class="tiny">CAPABILITIES VERIFIED PER MARKET AND INSTRUMENT. NO FUTURES SUPPORT IS ASSUMED.</div></div>
    """,
        unsafe_allow_html=True,
    )


st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
st.markdown(
    '<div class="panel-title">08 / ChartAnalyzer research bridge</div>', unsafe_allow_html=True
)
if not settings.chartanalyzer_enabled:
    st.info(
        "ChartAnalyzer bridge is disabled. Enable it in .env after starting the separate ChartAnalyzer API."
    )
else:
    ca = ChartAnalyzerClient(
        settings.chartanalyzer_base_url,
        timeout_seconds=settings.chartanalyzer_timeout_seconds,
    )
    health = ca.health()
    if health.ok:
        st.success("ChartAnalyzer API is reachable — read-only connection.")
        version = health.payload.get("version", health.payload.get("app_version", "API online"))
        st.caption(f"Service: {settings.chartanalyzer_base_url} • {version}")
        symbol = st.text_input("Futures research symbol", value="BTCUSDT", max_chars=24)
        if st.button("Fetch derivatives overview", disabled=not symbol.strip()):
            overview = ca.futures_overview(symbol.strip().upper())
            if overview.ok:
                st.json(overview.payload)
            else:
                st.warning(f"Overview unavailable: {overview.detail}")
    else:
        st.warning(f"ChartAnalyzer is not reachable: {health.detail}")
    st.caption(
        "GET-only research bridge. No exchange credentials or order endpoints are exposed to Atlas."
    )

st.markdown('<div class="panel-title">09 / Bybit public market data</div>', unsafe_allow_html=True)
st.caption(
    "Public, read-only V5 market data. No API key, account access, or order endpoint. "
    "Linear means Bybit USDT/USDC perpetual market data only."
)
market_type = st.selectbox("Market category", ["spot", "linear"], key="bybit_market_type")
bybit = BybitMarketDataProvider(market_type=market_type)
health_col, action_col = st.columns([1, 2])
with health_col:
    if st.button("Check Bybit connection"):
        health = bybit.health()
        if health["status"] == "online":
            st.success(f"Bybit {market_type}: online")
        else:
            st.warning(health.get("detail", "Bybit unavailable"))
with action_col:
    with st.form("bybit_ohlcv_form"):
        symbol = st.text_input("Symbol", value="BTCUSDT", max_chars=30)
        timeframe = st.selectbox("Timeframe", ["1m", "5m", "15m", "1h", "4h", "1d"])
        candle_limit = st.number_input("Candles", min_value=10, max_value=500, value=100)
        submitted = st.form_submit_button("Fetch public candles")
    if submitted:
        try:
            candles = bybit.fetch_ohlcv(symbol, timeframe, int(candle_limit))
            if not candles:
                st.warning("Bybit returned no candles; no market values are displayed.")
            else:
                st.success(f"Received {len(candles)} {market_type} candles from Bybit.")
                st.dataframe(
                    [
                        {
                            "time_utc": candle.timestamp.isoformat(),
                            "open": float(candle.open),
                            "high": float(candle.high),
                            "low": float(candle.low),
                            "close": float(candle.close),
                            "volume": float(candle.volume),
                        }
                        for candle in candles
                    ],
                    width="stretch",
                    hide_index=True,
                )
        except (BybitMarketDataError, ValueError) as exc:
            st.error(f"Market data unavailable: {exc}")
st.caption(
    "Data is for research only. No signals are authorized by this display; "
    "freshness and instrument support must be checked by downstream gates."
)

st.markdown(
    '<div class="panel-title">10 / Live futures agent run • OKX public feed</div>',
    unsafe_allow_html=True,
)
st.caption(
    "Runs the 15 deterministic specialist agents against confirmed OKX USDT-swap candles. "
    "Public read-only market data only; no API key, account access, or order execution."
)
with st.form("atlas_live_agent_scan"):
    scan_col1, scan_col2, scan_col3 = st.columns([1.2, 1, 1])
    with scan_col1:
        scan_symbol = st.text_input("Linear swap symbol", value="BTCUSDT", max_chars=24)
    with scan_col2:
        scan_timeframe = st.selectbox("Agent timeframe", ["5m", "15m", "1h", "4h"], index=1)
    with scan_col3:
        scan_limit = st.selectbox("Confirmed candles", [80, 120, 200, 300], index=1)
    run_scan = st.form_submit_button("RUN 15 SPECIALIST AGENTS", type="primary")

if run_scan:
    try:
        provider = OKXMarketDataProvider()
        candles = provider.fetch_ohlcv(scan_symbol.strip().upper(), scan_timeframe, int(scan_limit))
        derivatives_metrics = provider.fetch_derivatives_metrics(scan_symbol.strip().upper())
        interval_seconds = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}[scan_timeframe]
        scan = analyze_candles(
            candles,
            max_age_seconds=interval_seconds * 2 + 60,
            market_metrics=derivatives_metrics,
        )
        st.session_state["atlas_last_scan"] = scan
        st.session_state["atlas_last_scan_error"] = None
    except (OKXMarketDataError, ValueError) as exc:
        st.session_state["atlas_last_scan_error"] = str(exc)
        st.session_state.pop("atlas_last_scan", None)

if st.session_state.get("atlas_last_scan_error"):
    st.error(f"Live scan unavailable: {st.session_state['atlas_last_scan_error']}")

scan = st.session_state.get("atlas_last_scan")
if scan is not None:
    st.success(
        f"Executed {len(scan.agent_results)} agent evaluations using "
        f"{scan.source.upper()} confirmed {scan.timeframe} candles."
    )
    metric_cols = st.columns(4)
    metric_cols[0].metric("Last price", f"{scan.latest_price:,.4f}")
    metric_cols[1].metric("RSI (14)", f"{scan.context['rsi']:.2f}")
    metric_cols[2].metric("ATR %", f"{scan.context['atr_pct']:.3f}%")
    metric_cols[3].metric("Data age", f"{scan.data_age_seconds:.0f}s")
    st.caption(
        f"{scan.symbol} • candle UTC: {scan.latest_timestamp.isoformat()} • source: {scan.source}"
    )
    if scan.data_quality.allowed:
        st.success("Market-data quality gate: PASS")
    else:
        st.warning("Market-data quality gate: HOLD — " + "; ".join(scan.data_quality.reasons))

    if scan.consensus.side.value == "HOLD":
        st.warning(
            "Agent consensus: HOLD. No paper entry is authorized. "
            + "; ".join(scan.consensus.reasons)
        )
    else:
        st.info(
            f"Research consensus: {scan.consensus.side.value} "
            f"({scan.consensus.score:.1%}). This is not an order instruction."
        )

    st.dataframe(
        [
            {
                "Agent": result.agent,
                "Side": result.side.value,
                "Score": round(result.score, 3),
                "Eligible": result.eligible,
                "Veto": result.veto,
                "Evidence": "; ".join(result.reasons),
            }
            for result in scan.agent_results
        ],
        width="stretch",
        hide_index=True,
    )
    derivative_cols = st.columns(4)
    derivative_cols[0].metric(
        "Funding rate",
        f"{scan.context['funding_rate'] * 100:.4f}%"
        if "funding_rate" in scan.context
        else "Unavailable",
    )
    derivative_cols[1].metric(
        "Open interest",
        f"{scan.context['open_interest']:,.2f} BTC"
        if "open_interest" in scan.context
        else "Unavailable",
    )
    derivative_cols[2].metric(
        "Order-book imbalance",
        f"{scan.context['order_flow_imbalance'] * 100:+.1f}%"
        if "order_flow_imbalance" in scan.context
        else "Unavailable",
    )
    derivative_cols[3].metric(
        "Liquidation imbalance",
        f"{scan.context['liquidation_imbalance'] * 100:+.1f}%"
        if "liquidation_imbalance" in scan.context
        else "Unavailable",
    )
    st.info(
        "OKX supplies funding, current open interest, order-book depth and recent liquidation "
        "snapshots. Wallet balances and account equity are not requested or passed to any agent. "
        "Paper sizing will use a separate virtual ledger; it cannot change the market-direction votes."
    )


st.markdown(
    '<div class="panel-title">11 / Live execution interlock</div>',
    unsafe_allow_html=True,
)
# Durable state is local to this host. The dashboard has no verified user
# authentication yet, so audit identity is explicitly a local UI label.
control_store = SQLiteExecutionStateStore(
    Path(__file__).resolve().parent / "runtime" / "atlas_execution.sqlite3"
)
execution_status = control_store.snapshot()
# Streamlit retains widget values across reruns. Reconcile only when the durable
# revision changes, before the widget is instantiated in this run.
if st.session_state.get("atlas_control_revision") != execution_status.revision:
    st.session_state["atlas_live_request_toggle"] = execution_status.live_requested
    st.session_state["atlas_control_revision"] = execution_status.revision
execution_left, execution_right = st.columns([1.2, 1])
with execution_left:
    requested = st.toggle(
        "Request live trading review",
        value=execution_status.live_requested,
        disabled=execution_status.kill_switch_latched,
        help="Records intent only. PAPER mode and DRY_RUN remain enforced; no orders can be sent.",
        key="atlas_live_request_toggle",
    )
    if requested != execution_status.live_requested:
        if requested:
            control_store.request_live(actor="local-dashboard")
        else:
            control_store.disarm(actor="local-dashboard")
        st.rerun()
    st.caption(
        "This switch records an auditable request only. It cannot arm an exchange "
        "connection, authorize an order, or change PAPER mode."
    )
with execution_right:
    st.metric("Execution mode", execution_status.mode)
    st.metric("Live request", "REQUESTED" if execution_status.live_requested else "OFF")
    st.metric("Emergency stop", "LATCHED" if execution_status.kill_switch_latched else "CLEAR")

stop_col, reset_col = st.columns([1, 1])
with stop_col:
    if st.button("EMERGENCY STOP", type="primary", use_container_width=True, disabled=execution_status.kill_switch_latched):
        control_store.emergency_stop(actor="local-dashboard", reason="Dashboard emergency stop")
        st.rerun()
with reset_col:
    reset_phrase = st.text_input("Reset phrase", type="password", key="atlas_kill_reset_phrase")
    if st.button("Reset to PAPER", use_container_width=True, disabled=not execution_status.kill_switch_latched):
        try:
            control_store.reset_kill_switch(
                actor="local-dashboard", confirmation=reset_phrase
            )
            st.success("Emergency stop reset. Execution remains PAPER.")
            st.rerun()
        except RuntimeError as exc:
            st.error(str(exc))

audit = control_store.audit_events(limit=20)
if audit:
    st.dataframe(
        [
            {
                "Time (UTC)": event["occurred_at"],
                "Actor": event["actor"],
                "Action": event["action"],
                "Mode": f"{event['previous_mode']} → {event['next_mode']}",
                "Revision": event["revision"],
            }
            for event in audit
        ],
        width="stretch",
        hide_index=True,
    )

st.warning(
    "LIVE TRADING LOCKED — DRY_RUN is enabled, LIVE_TRADING_ENABLED is false, "
    "and no exchange order adapter exists. The request toggle is not a trading "
    "authorization. This local dashboard is not authenticated; do not expose it "
    "to an untrusted network."
)

latest_scan = st.session_state.get("atlas_last_scan")
st.markdown(render_neural_map(latest_scan), unsafe_allow_html=True)

st.markdown(
    '<div class="footerline">ATLAS TRADING AI • INTELLIGENCE BEFORE EXECUTION • RESEARCH / BACKTEST / PAPER ONLY</div>',
    unsafe_allow_html=True,
)
