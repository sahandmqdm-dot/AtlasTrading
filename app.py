"""Atlas Trading AI - dark multi-agent research command center."""

from __future__ import annotations

import ipaddress
import json
import os
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import pandas as pd
import streamlit as st

from atlas.analysis.chief_intelligence import build_chief_decision
from atlas.analysis.decision_history import recent_history, verify_history
from atlas.analysis.decision_validation import DecisionRecord, evaluate_decisions
from atlas.analysis.early_warning import audit_early_warning
from atlas.analysis.engine import analyze_candles
from atlas.backtesting.agent_replay import run_agent_replay
from atlas.backtesting.strategies import evaluate_strategy_suite
from atlas.backtesting.stress import (
    DEFAULT_FUTURES_STRESS_SCENARIOS,
    run_futures_stress,
)
from atlas.config import settings
from atlas.integrations.chartanalyzer import ChartAnalyzerClient
from atlas.market_data.base import OHLCV
from atlas.market_data.bybit import BybitMarketDataError, BybitMarketDataProvider
from atlas.market_data.fx_conversion import convert_rial_to_usd_equivalent, extract_usdt_irr_rate
from atlas.market_data.nobitex import NobitexMarketDataError, NobitexMarketDataProvider
from atlas.market_data.nobitex_scanner import scan_nobitex_spot_markets
from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider
from atlas.market_data.ramzinex import RamzinexMarketDataError, RamzinexMarketDataProvider
from atlas.market_data.rial_sizing import estimate_rial_spot_buy
from atlas.market_data.sentiment import AlternativeMeSentimentProvider, SentimentDataError
from atlas.safety import live_execution_check
from atlas.trading.futures_risk import FuturesRiskInput, assess_futures_position_risk
from atlas.trading.models import RiskParameters
from atlas.trading.risk import calculate_position_risk
from atlas.trading.signal_journal_bridge import evaluate_scan_targets, record_paper_candidate
from atlas.trading.signal_store import SignalStore
from atlas.trading.strategy_horizon import build_horizon_policy
from atlas.trading.strategy_plans import build_futures_scenarios
from atlas.ui.live_scan_state import clear_live_scan_state
from atlas.ui.neural_scene import render_3d_neural_map
from atlas.ui.paper_trading_panel import render_paper_trading_panel
from atlas.ui.status import (
    auto_analysis_status,
    chips_html,
    collect_status,
    hero_tags_html,
    panel_html,
    safety_card_html,
)
from atlas.ui.theme import inject_theme
from atlas.ui.timezone import format_tehran
from atlas.ui.validation_panel import render_validation_report, validate_cached


@st.cache_data(ttl=5, show_spinner=False)
def _shared_api_get(path: str) -> dict[str, object]:
    """Read local shared-backend state; no write or execution route is exposed."""
    base_url = os.getenv("ATLAS_API_CLIENT_URL", "http://127.0.0.1:8766").rstrip("/")
    parsed = urlsplit(base_url)
    try:
        host_ip = ipaddress.ip_address(parsed.hostname or "")
    except ValueError:
        raise RuntimeError("Shared API client URL must use a literal loopback or private IPv4 address") from None
    is_loopback = host_ip.is_loopback
    is_private = any(
        host_ip in ipaddress.ip_network(network)
        for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    )
    token = os.getenv("ATLAS_API_TOKEN", "").strip()
    if not token and is_loopback:
        # The API launcher provisions this local bearer secret for its own process.
        # Streamlit may be started independently, so read the same protected file
        # instead of silently making authenticated read-only routes look offline.
        token_path = os.path.join(
            os.path.dirname(__file__), "runtime", "secrets", "atlas_api_token.txt"
        )
        try:
            with open(token_path, encoding="utf-8") as token_file:
                token = token_file.read().strip()
        except OSError:
            token = ""
    if token and len(token) < 32:
        raise RuntimeError("Shared API bearer token is missing or too weak")
    if not is_loopback and (not is_private or parsed.scheme != "https" or len(token) < 32):
        raise RuntimeError("Remote Shared API requires HTTPS, RFC1918 address and a 32+ character bearer token")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"{base_url}{path}", headers=headers)
    try:
        with urlopen(request, timeout=1.5) as response:
            if response.status != 200:
                raise RuntimeError(f"Shared API returned HTTP {response.status}")
            payload = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Shared API unavailable: {type(exc).__name__}") from None
    if not isinstance(payload, dict):
        raise RuntimeError("Shared API returned a non-object response")
    return payload


def _configured_okx_provider() -> OKXMarketDataProvider:
    """Return the explicitly configured Futures provider; never ignore config drift."""
    if settings.futures_market_data_provider != "okx":
        raise OKXMarketDataError(
            "The primary Futures scan currently requires FUTURES_MARKET_DATA_PROVIDER=okx; "
            f"configured value is {settings.futures_market_data_provider!r}. "
            "No mock or alternate provider is substituted."
        )
    return OKXMarketDataProvider(base_url=settings.okx_api_base_url)


@st.cache_data(ttl=30, show_spinner=False)
def _cached_okx_candles(symbol: str, timeframe: str, limit: int) -> list[dict[str, str]]:
    """Cache primitive candle fields, never live OHLCV model instances."""
    candles = _configured_okx_provider().fetch_ohlcv(symbol, timeframe, limit)
    return [
        {
            "timestamp": candle.timestamp.isoformat(),
            "open": str(candle.open),
            "high": str(candle.high),
            "low": str(candle.low),
            "close": str(candle.close),
            "volume": str(candle.volume),
            "symbol": candle.symbol,
            "timeframe": candle.timeframe,
            "source": candle.source,
        }
        for candle in candles
    ]


def _restore_okx_candles(rows: list[dict[str, str]]) -> list[OHLCV]:
    """Rebuild current-process OHLCV instances from pickle-safe cache rows."""
    return [
        OHLCV(
            timestamp=datetime.fromisoformat(row["timestamp"]),
            open=Decimal(row["open"]),
            high=Decimal(row["high"]),
            low=Decimal(row["low"]),
            close=Decimal(row["close"]),
            volume=Decimal(row["volume"]),
            symbol=row["symbol"],
            timeframe=row["timeframe"],
            source=row["source"],
        )
        for row in rows
    ]


@st.cache_data(ttl=30, show_spinner=False)
def _cached_derivatives_metrics(symbol: str):
    return _configured_okx_provider().fetch_derivatives_metrics(symbol)


@st.cache_data(ttl=60, show_spinner=False)
def _cached_open_interest_change(symbol: str):
    return _configured_okx_provider().fetch_open_interest_change(symbol, period="1H", limit=24)


@st.cache_data(ttl=180, show_spinner=False)
def _cached_funding_history(symbol: str):
    return _configured_okx_provider().fetch_funding_rate_history(symbol, limit=100)


@st.cache_data(ttl=900, show_spinner=False)
def _cached_position_tiers(symbol: str):
    tiers = _configured_okx_provider().fetch_position_tiers(symbol, td_mode="isolated")
    return tiers, datetime.now(UTC)


@st.cache_data(ttl=10, show_spinner=False)
def _cached_okx_mark_price(symbol: str):
    return _configured_okx_provider().fetch_mark_price(symbol)


@st.cache_data(ttl=3600, show_spinner=False)
def _cached_contract_value(symbol: str):
    return _configured_okx_provider().fetch_contract_value(symbol)


@st.cache_data(ttl=60, show_spinner=False)
def _cached_sentiment():
    return AlternativeMeSentimentProvider().fetch_latest()


@st.cache_data(ttl=60, show_spinner=False)
def _cached_nobitex_spot_scan(limit: int, max_spread_pct: float):
    provider = NobitexMarketDataProvider()
    return scan_nobitex_spot_markets(provider, limit=limit, max_spread_pct=max_spread_pct)


@st.cache_data(ttl=10, show_spinner=False)
def _cached_nobitex_ticker(symbol: str) -> dict[str, object]:
    """Cache primitive public ticker fields; record fetch time separately."""
    ticker = NobitexMarketDataProvider().fetch_ticker(symbol)
    return {**ticker, "fetched_at": datetime.now(UTC).isoformat()}


@st.cache_data(ttl=60, show_spinner=False)
def _cached_ramzinex_usdt_irr_rate() -> dict[str, object]:
    """Fetch IRR per USDT from Ramzinex public spot; presentation-only FX proxy."""
    rows = RamzinexMarketDataProvider().fetch_market_pairs()
    rate = extract_usdt_irr_rate(rows)
    return {
        "rate_irr_per_usdt": str(rate),
        "fetched_at": datetime.now(UTC).isoformat(),
        "source": "Ramzinex public USDT/IRR spot",
    }


@st.cache_data(ttl=300, show_spinner=False)
def _cached_price_to_day_usd_irr() -> dict[str, object]:
    """Fetch independent Iranian free-market USD/IRR reference; display only."""
    from atlas.market_data.price_to_day import fetch_usd_irr

    return fetch_usd_irr()


st.set_page_config(
    page_title="ATLAS | Trading Intelligence",
    page_icon="A",
    layout="wide",
    initial_sidebar_state="collapsed",
)
inject_theme()
settings.validate()
live_execution_check()

# The Streamlit workspace consumes the same local read-only API contract intended
# for the mobile client. If the API is down, native research remains available.
_shared_health = None
_shared_safety = None
_shared_agents = None
_shared_bots = None
try:
    _shared_health = _shared_api_get("/api/v1/health")
    _shared_safety = _shared_api_get("/api/v1/system/safety")
    _shared_agents = _shared_api_get("/api/v1/agents")
    _shared_bots = _shared_api_get("/api/v1/fleet/bots")
    with st.expander("SHARED BACKEND / MULTI-CLIENT STATUS", expanded=False):
        _shared_cols = st.columns(4)
        _shared_cols[0].metric("Shared API", str(_shared_health.get("status", "UNKNOWN")).upper())
        _shared_cols[1].metric("Specialist roster", int(_shared_agents.get("count", 0)))
        _shared_cols[2].metric("Paper bots", int(_shared_bots.get("count", 0)))
        _shared_cols[3].metric(
            "Execution",
            "LOCKED" if not _shared_safety.get("live_trading_enabled", True) else "UNSAFE",
        )
        st.caption(
            "Streamlit reads safety, specialist roster and paper-bot registry from the shared API. "
            "The API is loopback-only at present; Android remote access remains disabled until "
            "a private-network address, strong bearer token and TLS certificate are configured."
        )
        if _shared_bots.get("bots"):
            st.dataframe(_shared_bots["bots"], width="stretch", hide_index=True)
        else:
            st.info("No paper bot profiles are registered yet.")
except (RuntimeError, TypeError, ValueError) as _shared_api_error:
    st.warning(f"Shared backend is offline; local research remains available. {_shared_api_error}")

# Display-only FX snapshot; conversion must not influence trading/Risk Engine calculations.
_dashboard_fx_rate = None
_dashboard_fx = None
try:
    _dashboard_fx = _cached_ramzinex_usdt_irr_rate()
    _dashboard_fx_rate = Decimal(str(_dashboard_fx["rate_irr_per_usdt"]))
    _dashboard_fx_cols = st.columns(3)
    _dashboard_fx_cols[0].metric("USDT / IRR (FX proxy)", f"{_dashboard_fx_rate:,.0f} IRR")
    _dashboard_fx_cols[1].metric(
        "USDT / Toman (proxy)", f"{_dashboard_fx_rate / Decimal(10):,.0f} Toman"
    )
    _dashboard_fx_cols[2].metric(
        "1 IRR in USD-equiv.", f"${float(Decimal(1) / _dashboard_fx_rate):.10f}"
    )
    st.caption(
        f"USD-equivalent display only. Rate from Ramzinex public USDT/IRR spot; fetched {_dashboard_fx['fetched_at']}. USDT is only a USD proxy, not an exact USD rate. Trading and risk calculations remain in their native quote units."
    )
except Exception as _dashboard_fx_error:
    st.warning(
        f"FX conversion unavailable; dashboard continues in native quote currencies. {_dashboard_fx_error}"
    )

# Independent cash-USD quote: never substitute this into the USDT/IRR series.
try:
    _cash_usd_fx = _cached_price_to_day_usd_irr()
    _cash_usd_rate_irr = Decimal(str(_cash_usd_fx["rate_irr_per_usd"]))
    _cash_usd_rate_toman = Decimal(str(_cash_usd_fx["rate_toman_per_usd"]))
    _cash_fx_cols = st.columns(3)
    _cash_fx_cols[0].metric("USD cash / IRR ? PriceToDay", f"{_cash_usd_rate_irr:,.0f} IRR")
    _cash_fx_cols[1].metric("USD cash / Toman", f"{_cash_usd_rate_toman:,.0f} Toman")
    if _dashboard_fx_rate and _cash_usd_rate_irr > 0 and not _cash_usd_fx.get("stale"):
        _usdt_premium_pct = (_dashboard_fx_rate / _cash_usd_rate_irr - Decimal(1)) * Decimal(100)
        _cash_fx_cols[2].metric("USDT premium vs USD cash", f"{_usdt_premium_pct:+.2f}%")
    else:
        _cash_fx_cols[2].metric("USDT premium vs USD cash", "N/A")
    _cash_fx_age = int(_cash_usd_fx.get("age_seconds", 0))
    _cash_fx_caption = (
        f"PriceToDay source time: {_cash_usd_fx.get('source_time')} | "
        f"quote age: {_cash_fx_age:,} sec | "
        "Independent USD cash reference; not USDT and not used by trading/risk sizing."
    )
    if _cash_usd_fx.get("stale"):
        st.warning("PriceToDay USD/IRR quote is stale; treat it as reference-only.")
    st.caption(_cash_fx_caption)
except Exception as _cash_fx_error:
    st.info(f"PriceToDay USD/IRR reference unavailable: {type(_cash_fx_error).__name__}. USDT reference remains separate.")


# Status is presentation-only and derived from current settings/session evidence.
latest_scan = st.session_state.get("atlas_last_scan")
_scan_epoch = st.session_state.get("atlas_last_scan_epoch")
try:
    _scan_age_seconds = (
        max(0.0, datetime.now(UTC).timestamp() - float(_scan_epoch))
        if _scan_epoch is not None
        else None
    )
except (TypeError, ValueError, OverflowError):
    _scan_age_seconds = None
_scan_quality = getattr(latest_scan, "data_quality", None)
_scan_quality_allowed = getattr(_scan_quality, "allowed", None)
_status_snapshot = collect_status(
    dry_run=settings.dry_run,
    live_enabled=settings.live_trading_enabled,
    provider=getattr(latest_scan, "source", None)
    or f"configured:{settings.futures_market_data_provider}",
    version=os.getenv("APP_VERSION"),
    api_health=_shared_health if isinstance(_shared_health, dict) else None,
    api_safety=_shared_safety if isinstance(_shared_safety, dict) else None,
    has_scan=latest_scan is not None,
    scan_error=st.session_state.get("atlas_last_scan_error"),
    quality_allowed=_scan_quality_allowed if isinstance(_scan_quality_allowed, bool) else None,
    scan_age_seconds=_scan_age_seconds,
)

st.markdown(
    """
    <div class="topbar">
      <div>
        <div class="brand">ATLAS<span>.</span></div>
        <div class="subbrand">MULTI-AGENT MARKET INTELLIGENCE</div>
      </div>
      <div class="topmeta">
        RESEARCH & SIMULATION / EXCHANGE-AGNOSTIC<br>
        READ-ONLY MARKET EVIDENCE
      </div>
    </div>
    """,
    unsafe_allow_html=True,
)
st.markdown(chips_html(_status_snapshot.chips()), unsafe_allow_html=True)
st.markdown(
    '<nav class="atlas-nav" aria-label="Dashboard sections">'
    '<a href="#live-price-structure">MARKET</a>'
    '<a href="#final-independent-adjudicator">DECISIONS</a>'
    '<a href="#strategy-validation-historical-robustness">VALIDATION</a>'
    '<a href="#signal-conflict-early-warning">WARNINGS</a>'
    '<a href="#futures-stress-test-isolated-paper-research">RISK LAB</a>'
    '</nav>',
    unsafe_allow_html=True,
)


# Keep the neural command surface at the top of the workspace. Its fragment
# independently paints the latest scan while the research fragment refreshes data.
_neural_refresh = st.session_state.get("atlas_refresh_seconds", 30)
_neural_enabled = st.session_state.get("atlas_auto_analysis", False)


@st.fragment(run_every=_neural_refresh if _neural_enabled else None)
def render_top_neural_orchestration():
    current_scan = st.session_state.get("atlas_last_scan")
    current_error = st.session_state.get("atlas_last_scan_error")
    try:
        current_chief = build_chief_decision(
            current_scan,
            st.session_state.get("atlas_futures_risk_report"),
            st.session_state.get("atlas_mark_price_data"),
        )
    except (TypeError, ValueError, AttributeError, OverflowError) as chief_error:
        current_chief = build_chief_decision(None, None, None)
        current_error = current_error or f"Chief Intelligence fail-closed: {chief_error}"
    render_3d_neural_map(current_scan, current_error, current_chief)
    if current_scan is not None and current_scan.agent_results:
        st.markdown("#### SPECIALIST INSPECTOR / INDIVIDUAL EVIDENCE")
        result_by_name = {item.agent: item for item in current_scan.agent_results}
        agent_names = list(result_by_name)
        requested_agent = st.query_params.get("atlas_agent")
        if (
            requested_agent in agent_names
            and st.session_state.get("atlas_selected_specialist") != requested_agent
        ):
            st.session_state["atlas_selected_specialist"] = requested_agent

        def sync_agent_query_param():
            st.query_params["atlas_agent"] = st.session_state["atlas_selected_specialist"]

        selected_agent = st.selectbox(
            "Inspect one of the reporting specialists",
            options=agent_names,
            format_func=lambda value: value.replace("_", " ").title(),
            key="atlas_selected_specialist",
            on_change=sync_agent_query_param,
        )
        selected_result = result_by_name[selected_agent]
        purpose = {
            "market_regime": "Classifies the prevailing market regime from trend and volatility evidence.",
            "trend_analysis": "Evaluates EMA alignment, trend strength and directional momentum.",
            "technical_analysis": "Reviews RSI, Bollinger position and momentum indicators.",
            "price_action": "Evaluates candle structure, wick behaviour and price-action signals.",
            "market_structure": "Checks structural breakouts and directional market structure.",
            "support_resistance": "Measures proximity to detected support, resistance and target levels.",
            "volume_analysis": "Checks relative volume and volume-direction confirmation.",
            "order_flow": "Evaluates order-book imbalance and spread quality.",
            "open_interest": "Interprets open-interest changes alongside price movement.",
            "funding_rate": "Checks funding-rate pressure and crowding thresholds.",
            "liquidation_analysis": "Evaluates liquidation-flow imbalance and liquidation activity.",
            "volatility": "Measures ATR and volatility regime against configured limits.",
            "sentiment": "Evaluates the available sentiment score; missing sentiment is not fabricated.",
            "risk_management": "Applies the independent market/risk eligibility gate.",
            "portfolio_manager": "Checks supplied paper-exposure constraints; it does not read wallet balances.",
        }
        evidence_keys = {
            "market_regime": ("regime", "regime_detail", "trend_strength", "volatility_regime"),
            "trend_analysis": (
                "ema_fast",
                "ema_slow",
                "ema_mid",
                "ema_long",
                "trend_strength",
                "momentum_5_pct",
                "momentum_20_pct",
            ),
            "technical_analysis": (
                "rsi",
                "bollinger_position",
                "macd_line",
                "macd_signal",
                "atr_pct",
            ),
            "price_action": (
                "price_action_signal",
                "candle_body_ratio",
                "upper_wick_ratio",
                "lower_wick_ratio",
                "close_location",
            ),
            "market_structure": (
                "breakout_up",
                "breakout_down",
                "structure",
                "recent_high",
                "recent_low",
            ),
            "support_resistance": (
                "support",
                "resistance",
                "support_distance_pct",
                "resistance_distance_pct",
            ),
            "volume_analysis": ("volume_ratio", "volume_direction", "volume_confirmation"),
            "order_flow": ("order_flow_imbalance", "spread_pct", "best_bid", "best_ask"),
            "open_interest": ("open_interest_change_pct", "price_change_pct", "open_interest"),
            "funding_rate": ("funding_rate", "funding_threshold"),
            "liquidation_analysis": ("liquidation_imbalance", "liquidation_count"),
            "volatility": ("atr_pct", "max_atr_pct", "volatility_regime", "squeeze"),
            "sentiment": ("sentiment_score", "sentiment_source"),
            "risk_management": ("risk_ok", "risk_status", "mark_price", "liquidation_distance_pct"),
            "portfolio_manager": (
                "paper_exposure_pct",
                "max_paper_exposure_pct",
                "paper_open_positions",
                "max_paper_open_positions",
                "paper_directional_exposure_pct",
                "paper_portfolio_correlation_risk",
            ),
        }
        state = (
            "VETO"
            if selected_result.veto
            else (selected_result.side.value if selected_result.eligible else "WAIT")
        )
        state_color = {
            "LONG": "#43e6b1",
            "SHORT": "#ff789d",
            "HOLD": "#ffc66d",
            "WAIT": "#91aabd",
            "VETO": "#ffb454",
        }.get(state, "#91aabd")
        with st.container(border=True):
            left, right = st.columns([1.1, 2.2])
            with left:
                st.markdown(f"**{selected_agent.replace('_', ' ').title()}**")
                st.markdown(
                    f'<div style="font:700 22px Inter;color:{state_color}">{state}</div>',
                    unsafe_allow_html=True,
                )
                st.metric("Evidence score", f"{selected_result.score:.1%}")
                st.metric("Eligible", "YES" if selected_result.eligible else "NO")
                st.metric("Veto", "ACTIVE" if selected_result.veto else "NONE")
            with right:
                st.caption(purpose.get(selected_agent, "Specialist role description unavailable."))
                st.markdown("**Reasoning / evidence returned by this specialist**")
                if selected_result.reasons:
                    for reason in selected_result.reasons:
                        st.write(f"- {reason}")
                else:
                    st.info("This specialist returned no textual reasons.")
                present = {
                    key: current_scan.context[key]
                    for key in evidence_keys.get(selected_agent, ())
                    if key in current_scan.context
                }
                st.markdown("**Input evidence available in the latest scan**")
                if present:
                    st.dataframe(
                        [
                            {"Input": key, "Observed value": str(value)}
                            for key, value in present.items()
                        ],
                        hide_index=True,
                        width="stretch",
                    )
                else:
                    st.info("No mapped input fields were present in this scan context.")
            st.caption(
                f"Scan: {current_scan.symbol} · {current_scan.timeframe} · "
                f"{current_scan.source} · candle {format_tehran(current_scan.latest_timestamp)}"
            )
        st.caption(
            "Inspector displays the specialist's actual returned result and available scan context. "
            "It does not reconstruct hidden reasoning or infer missing evidence."
        )
    if current_scan is not None:
        decision = current_scan.decision
        signal_side = decision.directional_side.value if decision.directional_side else "HOLD"
        aligned = (
            decision.alignment_status == "ALIGNED"
            and decision.data_status == "PASS"
            and decision.risk_status == "PASS"
        )
        st.markdown("**MARKET SNAPSHOT**")
        summary_cols = st.columns(5)
        summary_cols[0].metric(
            "Symbol / timeframe", f"{current_scan.symbol} / {current_scan.timeframe}"
        )
        summary_cols[1].metric("Last price", f"{current_scan.latest_price:,.8g}")
        summary_cols[2].metric(
            "Research consensus",
            current_scan.consensus.side.value,
            f"Evidence share (not probability): {decision.research_evidence_share:.1%}",
        )
        summary_cols[3].metric(
            "Signal alignment",
            signal_side if aligned else "WAIT",
            f"Directional engine: {signal_side} | model score {decision.directional_confidence:.0%}",
        )
        summary_cols[4].metric(
            "Data quality",
            "PASS" if current_scan.data_quality.allowed else "BLOCKED",
            f"Age {current_scan.data_age_seconds:.0f}s",
        )

        st.markdown("**UNIFIED DECISION STATE**")
        decision_cols = st.columns(5)
        decision_cols[0].metric("Data gate", decision.data_status)
        decision_cols[1].metric("Risk gate", decision.risk_status)
        decision_cols[2].metric("Alignment", decision.alignment_status)
        decision_cols[3].metric("Strategy", decision.strategy_status)
        decision_cols[4].metric("Entry authorization", decision.entry_authorization)
        score_cols = st.columns(5)
        score_cols[0].metric(
            "Intelligence score",
            f"{decision.intelligence_score:.1f}/100",
            "Research readiness only - not win probability",
        )
        for index, (component, value) in enumerate(decision.score_components, start=1):
            score_cols[index].metric(f"{component.title()} component", f"{value:.0f}/100")
        st.caption(
            f"Eligible specialist votes: LONG {decision.long_votes} | "
            f"SHORT {decision.short_votes} | HOLD {decision.hold_votes} | "
            f"VETO {len(decision.veto_agents)}. Research consensus is not an order."
        )
        if decision.blockers:
            st.caption("Decision blockers: " + " | ".join(decision.blockers))

        st.markdown("**FUTURES SCENARIO LEVELS | LONG / SHORT**")
        live_candles_top = st.session_state.get("atlas_live_candles", [])
        if current_scan.data_quality.allowed and live_candles_top:
            try:
                top_plans = build_futures_scenarios(
                    live_candles_top,
                    data_valid=current_scan.data_quality.allowed,
                    parameters=RiskParameters(),
                )
                top_long, top_short = st.columns(2)
                with top_long:
                    st.markdown(f"**LONG | {top_plans.long.status}**")
                    long_metrics = st.columns(3)
                    long_metrics[0].metric("Entry", f"{top_plans.long.entry:,.8g}")
                    long_metrics[1].metric("Stop", f"{top_plans.long.stop_loss:,.8g}")
                    long_metrics[2].metric("TP2", f"{top_plans.long.take_profit_2:,.8g}")
                    st.caption(
                        f"Qty {top_plans.long.quantity:.8g} | Risk {top_plans.long.risk_quote:.4f} quote | "
                        f"R/R {top_plans.long.reward_risk:.1f}:1"
                    )
                with top_short:
                    st.markdown(f"**SHORT | {top_plans.short.status}**")
                    short_metrics = st.columns(3)
                    short_metrics[0].metric("Entry", f"{top_plans.short.entry:,.8g}")
                    short_metrics[1].metric("Stop", f"{top_plans.short.stop_loss:,.8g}")
                    short_metrics[2].metric("TP2", f"{top_plans.short.take_profit_2:,.8g}")
                    st.caption(
                        f"Qty {top_plans.short.quantity:.8g} | Risk {top_plans.short.risk_quote:.4f} quote | "
                        f"R/R {top_plans.short.reward_risk:.1f}:1"
                    )
                if top_plans.candidate is None:
                    st.warning(
                        f"No confirmed setup ({top_plans.setup_status}). These are ATR scenarios, "
                        "not entry triggers; Atlas remains WAIT."
                    )
                elif not aligned:
                    st.info(
                        f"Setup candidate: {top_plans.candidate.value} ({top_plans.setup_name}); "
                        "specialist consensus/directional alignment is missing, so entry remains WAIT."
                    )
                else:
                    st.info(
                        f"Setup candidate {top_plans.candidate.value} detected, but this display "
                        "does not authorize an order. Paper entry requires separate safety gates."
                    )
            except ValueError as scenario_error:
                st.warning(f"Scenario levels unavailable: {scenario_error}")
        else:
            st.warning(
                "Scenario levels unavailable: market-data gate is blocked or candles are missing."
            )
        live_cols = st.columns(4)
        live_cols[0].metric(
            "Funding",
            f"{current_scan.context['funding_rate'] * 100:.4f}%"
            if "funding_rate" in current_scan.context
            else "Unavailable",
        )
        live_cols[1].metric(
            "Open interest",
            f"{current_scan.context['open_interest']:,.4f}"
            if "open_interest" in current_scan.context
            else "Unavailable",
        )
        live_cols[2].metric(
            "Order-book imbalance",
            f"{current_scan.context['order_flow_imbalance'] * 100:+.1f}%"
            if "order_flow_imbalance" in current_scan.context
            else "Unavailable",
        )
        live_cols[3].metric(
            "Liquidation imbalance",
            f"{current_scan.context['liquidation_imbalance'] * 100:+.1f}%"
            if "liquidation_imbalance" in current_scan.context
            else "Unavailable",
        )
        st.caption(
            f"Last refresh: {st.session_state.get('atlas_last_scan_at', 'N/A')} | source: {current_scan.source}"
        )
        st.caption(
            f"AGENT REPORTING / ORCHESTRATION CORE | "
            f"{st.session_state.get('atlas_last_scan_at', 'Awaiting timestamp')} | "
            f"{len(current_scan.agent_results)}/15 specialists reporting"
        )
    elif current_error:
        st.warning(f"Neural orchestration is waiting for valid market data: {current_error}")
    else:
        st.caption(
            "Neural visualization is ready; specialist telemetry appears after the first successful scan."
        )


render_top_neural_orchestration()

st.markdown(
    '<div class="layout-picker"><span>WORKSPACE LAYOUT</span></div>',
    unsafe_allow_html=True,
)
dashboard_layout = st.selectbox(
    "Choose your command center",
    ["AI Command Center", "Professional Trading Terminal", "Minimal Workspace"],
    index=0,
    key="atlas_dashboard_layout",
    label_visibility="collapsed",
)
st.caption(
    "Switch layouts at any time. All views use the same live scan, evidence and safety controls."
)

auto_control_col, interval_control_col, live_status_col = st.columns([1.2, 0.8, 1.2])
with auto_control_col:
    auto_analysis = st.toggle(
        "Continuous analysis for all agents", value=False, key="atlas_auto_analysis"
    )
with interval_control_col:
    refresh_seconds = st.selectbox(
        "Refresh interval",
        [15, 30, 60],
        index=1,
        format_func=lambda x: f"every {x}s",
        key="atlas_refresh_seconds",
    )
with live_status_col:
    st.markdown(
        chips_html([auto_analysis_status(auto_analysis, refresh_seconds)]),
        unsafe_allow_html=True,
    )

latest_scan = st.session_state.get("atlas_last_scan")

if dashboard_layout == "AI Command Center":
    hero_left, hero_right = st.columns([1.8, 1], gap="large")
    with hero_left:
        st.markdown(
            f"""
            <div class="hero-panel">
              <div class="eyebrow">ATLAS / INTELLIGENCE OPERATIONS</div>
              <h1>AI Command Center</h1>
              <p>One coordinated view of specialist reasoning, market evidence and system safeguards.</p>
              <div class="hero-tags">{hero_tags_html(_status_snapshot)}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        a, b, c, d = st.columns(4)
        a.metric("Latest specialist reports", f"{len(latest_scan.agent_results)}/15" if latest_scan else "NOT RUN")
        b.metric("Last consensus", latest_scan.consensus.side.value if latest_scan else "WAITING")
        c.metric("Confidence", f"{latest_scan.consensus.score:.1%}" if latest_scan else "N/A")
        d.metric(
            "Data quality",
            "PASS"
            if latest_scan and latest_scan.data_quality.allowed
            else "WAIT"
            if not latest_scan
            else "BLOCKED",
        )
    with hero_right:
        st.markdown(safety_card_html(_status_snapshot), unsafe_allow_html=True)

elif dashboard_layout == "Professional Trading Terminal":
    st.markdown(
        """
        <div class="hero-panel terminal-hero">
          <div class="eyebrow">ATLAS / MARKET OPERATIONS</div>
          <h1>Professional Trading Terminal</h1>
          <p>Dense operational workspace for market feed, agent telemetry and risk supervision.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    left, center, right = st.columns([1, 1.35, 1], gap="medium")
    with left:
        st.markdown(
            panel_html(
                "SYSTEM STATUS",
                [
                    ("Execution", _status_snapshot.execution),
                    ("Mode", _status_snapshot.mode),
                    ("Market feed", _status_snapshot.provider),
                    ("Data quality", _status_snapshot.data),
                ],
            ),
            unsafe_allow_html=True,
        )
    with center:
        st.markdown('<div class="panel-title">MARKET INTELLIGENCE</div>', unsafe_allow_html=True)
        t1, t2 = st.columns(2)
        t3, t4 = st.columns(2)
        t1.metric("Last price", f"{latest_scan.latest_price:,.4f}" if latest_scan else "N/A")
        t2.metric("Consensus", latest_scan.consensus.side.value if latest_scan else "WAITING")
        t3.metric(
            "Funding rate",
            f"{latest_scan.context['funding_rate'] * 100:.4f}%"
            if latest_scan and "funding_rate" in latest_scan.context
            else "Unavailable",
        )
        t4.metric(
            "Data quality",
            "PASS"
            if latest_scan and latest_scan.data_quality.allowed
            else "WAIT"
            if not latest_scan
            else "BLOCKED",
        )
    with right:
        st.markdown(
            panel_html(
                "RISK SUPERVISION",
                [
                    ("Live execution", _status_snapshot.execution),
                    ("Data gate", _status_snapshot.data),
                    ("Shared API", _status_snapshot.api),
                ],
                headline=_status_snapshot.execution,
            ),
            unsafe_allow_html=True,
        )
else:
    st.markdown(
        """
    <div class="hero-panel minimal-hero"><div class="eyebrow">ATLAS / FOCUSED VIEW</div>
    <h1>Minimal Workspace</h1><p>Essential market, consensus and protection indicators.</p></div>
    """,
        unsafe_allow_html=True,
    )
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Latest specialist reports", f"{len(latest_scan.agent_results)}/15" if latest_scan else "NOT RUN")
    m2.metric("Consensus", latest_scan.consensus.side.value if latest_scan else "WAITING")
    m3.metric("Confidence", f"{latest_scan.consensus.score:.1%}" if latest_scan else "N/A")
    m4.metric("Execution", _status_snapshot.execution.value)


@st.fragment(run_every=refresh_seconds if auto_analysis else None)
def render_live_research():
    """Refresh public market evidence and rerun all 15 deterministic specialists."""
    st.markdown(
        '<div class="panel-title">10 / Live futures agent run | OKX public feed</div>',
        unsafe_allow_html=True,
    )
    st.caption(
        "Runs the 15 deterministic specialist agents against confirmed OKX USDT-swap candles. "
        "Public read-only market data only; no API key, account access, or order execution. "
        "Candles cached 30s; derivatives 30s; OI 60s; funding 180s; risk tiers 1h."
    )

    @st.cache_data(ttl=300, show_spinner=False)
    def _available_okx_symbols() -> list[str]:
        return _configured_okx_provider().fetch_available_symbols()

    try:
        available_symbols = _available_okx_symbols()
        symbol_list_note = f"{len(available_symbols)} live USDT perpetual markets loaded from OKX."
    except OKXMarketDataError as symbol_error:
        # Never expose a hard-coded market list as if it were verified exchange data.
        available_symbols = []
        symbol_list_note = (
            f"Live futures market list unavailable; scanning is disabled. {symbol_error}"
        )

    if not available_symbols:
        st.error(symbol_list_note)
        st.info(
            "Atlas requires a confirmed live USDT perpetual instrument list. "
            "No fallback symbols or synthetic market data are shown."
        )
        return

    default_symbol_index = (
        available_symbols.index("BTCUSDT") if "BTCUSDT" in available_symbols else 0
    )
    scan_col1, scan_col2, scan_col3 = st.columns([1.2, 1, 1])
    with scan_col1:
        scan_symbol = st.selectbox(
            "Select a USDT perpetual contract",
            available_symbols,
            index=default_symbol_index,
            format_func=lambda symbol: f"{symbol.removesuffix('USDT')} / USDT Perpetual",
            key="atlas_scan_symbol",
        )
    with scan_col2:
        scan_timeframe = st.selectbox("Agent timeframe", ["5m", "15m", "1h", "4h"], index=1)
    with scan_col3:
        scan_limit = st.selectbox(
            "Confirmed candles", [80, 120, 200, 300, 600, 900, 1200, 1440], index=3
        )
    run_scan = st.button("RUN 15 SPECIALIST AGENTS NOW", type="primary")
    st.caption(symbol_list_note)

    # Run one real scan on the first dashboard visit. Previously, the scan only
    # ran after a button click or enabling continuous analysis, leaving the
    # neural scene indefinitely at WAIT / 0 of 15 on a fresh session.
    initial_scan = not st.session_state.get("atlas_initial_scan_attempted", False)
    should_run_scan = run_scan or auto_analysis or initial_scan
    if should_run_scan:
        st.session_state["atlas_initial_scan_attempted"] = True
        try:
            provider = _configured_okx_provider()
            cached_candle_rows = _cached_okx_candles(scan_symbol, scan_timeframe, int(scan_limit))
            candles = _restore_okx_candles(cached_candle_rows)
            normalized_symbol = scan_symbol
            # Core candle evidence is sufficient to execute the 15 specialists.
            # Derivatives, sentiment and risk metadata are independent evidence
            # families: their outages must degrade only the dependent specialists
            # and risk gate, not suppress the entire research run.
            optional_feed_errors: dict[str, str] = {}
            derivatives_metrics: dict[str, float | int] = {}
            try:
                derivatives_metrics.update(_cached_derivatives_metrics(normalized_symbol))
            except OKXMarketDataError as exc:
                optional_feed_errors["current_derivatives"] = f"{type(exc).__name__}: {exc}"

            try:
                oi_history = _cached_open_interest_change(normalized_symbol)
                derivatives_metrics["open_interest_change_pct"] = oi_history[
                    "open_interest_change_pct"
                ]
                st.session_state["atlas_oi_history_meta"] = oi_history
            except (OKXMarketDataError, ValueError) as exc:
                st.session_state["atlas_oi_history_meta"] = None
                optional_feed_errors["open_interest_history"] = f"{type(exc).__name__}: {exc}"

            # Funding history is auxiliary to the live scan; current funding,
            # when available, is already included in derivatives_metrics.
            try:
                funding_history = _cached_funding_history(normalized_symbol)
                st.session_state["atlas_funding_history_error"] = None
            except OKXMarketDataError as exc:
                funding_history = {}
                st.session_state["atlas_funding_history_error"] = str(exc)
                optional_feed_errors["funding_history"] = f"{type(exc).__name__}: {exc}"
            st.session_state["atlas_funding_history"] = funding_history
            st.session_state["atlas_funding_symbol"] = provider._instrument_id(normalized_symbol)

            try:
                sentiment = _cached_sentiment()
                derivatives_metrics["sentiment_score"] = sentiment.normalized_score
                st.session_state["atlas_sentiment_observation"] = sentiment
                st.session_state["atlas_sentiment_error"] = None
            except SentimentDataError as exc:
                st.session_state.pop("atlas_sentiment_observation", None)
                st.session_state["atlas_sentiment_error"] = str(exc)
                optional_feed_errors["sentiment"] = f"{type(exc).__name__}: {exc}"

            # Risk metadata is deliberately independent from specialist research.
            # Missing tiers/contract metadata keeps risk authorization unavailable.
            tiers: list[dict[str, float | int | str]] = []
            tiers_fetched_at = None
            try:
                tiers, tiers_fetched_at = _cached_position_tiers(normalized_symbol)
            except OKXMarketDataError as exc:
                optional_feed_errors["position_tiers"] = f"{type(exc).__name__}: {exc}"

            contract_value = None
            try:
                contract_value = _cached_contract_value(normalized_symbol)
            except OKXMarketDataError as exc:
                optional_feed_errors["contract_metadata"] = f"{type(exc).__name__}: {exc}"

            mark_price_data = None
            mark_price_error = None
            try:
                mark_price_data = _cached_okx_mark_price(normalized_symbol)
            except OKXMarketDataError as exc:
                mark_price_error = str(exc)
                optional_feed_errors["mark_price"] = f"{type(exc).__name__}: {exc}"

            latest_price = float(candles[-1].close)
            selected_tier = None
            if tiers and contract_value is not None and contract_value > 0:
                virtual_quantity = 100.0 / latest_price
                contract_count = virtual_quantity / contract_value
                matching_tiers = [
                    tier for tier in tiers
                    if tier["min_size"] <= contract_count <= tier["max_size"]
                ]
                if matching_tiers:
                    selected_tier = min(matching_tiers, key=lambda tier: tier["tier"])
                    derivatives_metrics["exchange_maintenance_margin_rate"] = selected_tier[
                        "maintenance_margin_rate"
                    ]
                    derivatives_metrics["exchange_initial_margin_rate"] = selected_tier[
                        "initial_margin_rate"
                    ]
                    derivatives_metrics["exchange_risk_tier"] = selected_tier["tier"]
                else:
                    optional_feed_errors["risk_tier_match"] = (
                        "No fetched exchange risk tier matches the fixed $100 paper notional."
                    )
            else:
                optional_feed_errors["risk_metadata"] = (
                    "Exchange position tiers or contract value unavailable; risk remains blocked."
                )
            st.session_state["atlas_optional_feed_errors"] = optional_feed_errors

            interval_seconds = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}[scan_timeframe]
            scan = analyze_candles(
                candles,
                max_age_seconds=interval_seconds + 60,
                market_metrics=derivatives_metrics,
            )
            directional = scan.directional_signal
            position_risk = None
            if (
                directional.direction is not None
                and directional.stop_loss is not None
                and selected_tier is not None
                and contract_value is not None
            ):
                position_risk = calculate_position_risk(
                    directional.direction,
                    directional.entry_price,
                    directional.stop_loss,
                    RiskParameters(),
                    exchange_tiers=tiers,
                    contract_value=contract_value,
                )
            futures_risk_report = None
            if (
                directional.direction is not None
                and mark_price_data is not None
                and selected_tier is not None
            ):
                try:
                    mark_fetched_at = datetime.fromisoformat(str(mark_price_data["timestamp"]))
                    futures_risk_report = assess_futures_position_risk(
                        FuturesRiskInput(
                            symbol=normalized_symbol,
                            direction=directional.direction,
                            entry_price=float(directional.entry_price),
                            mark_price=float(mark_price_data["mark_price"]),
                            quantity=100.0 / float(directional.entry_price),
                            leverage=1.0,
                            maintenance_margin_rate=float(selected_tier["maintenance_margin_rate"]),
                            tier_source=str(selected_tier["source"]),
                            tier_fetched_at=tiers_fetched_at,
                            tier_symbol=normalized_symbol,
                            max_leverage=float(selected_tier["max_leverage"]),
                            mark_price_source=str(mark_price_data["source"]),
                            mark_fetched_at=mark_fetched_at,
                            max_tier_age_seconds=900,
                            max_mark_age_seconds=30,
                        )
                    )
                except (KeyError, TypeError, ValueError, OverflowError) as mark_risk_error:
                    mark_price_error = str(mark_risk_error)
            st.session_state["atlas_position_risk"] = position_risk
            st.session_state["atlas_futures_risk_report"] = futures_risk_report
            st.session_state["atlas_mark_price_data"] = mark_price_data
            st.session_state["atlas_mark_price_error"] = mark_price_error
            st.session_state["atlas_tiers_fetched_at"] = tiers_fetched_at
            st.session_state["atlas_last_scan"] = scan
            st.session_state["atlas_live_candles"] = candles
            st.session_state["atlas_last_scan_at"] = format_tehran(datetime.now(UTC), "%H:%M:%S")
            st.session_state["atlas_last_scan_epoch"] = datetime.now(UTC).timestamp()
            st.session_state["atlas_last_scan_error"] = None
        except (OKXMarketDataError, ValueError) as exc:
            # A failed refresh invalidates every cached decision/risk object from
            # the previous snapshot. Never let stale approvals reach Paper Trading.
            clear_live_scan_state(st.session_state)
            st.session_state["atlas_last_scan_error"] = str(exc)

        # The neural scene is rendered in a separate fragment above this one.
        # Refresh the full app after the first/manual scan so its 15-node payload
        # reflects the newly stored reports instead of remaining at WAIT / 0.
        if initial_scan or run_scan:
            st.rerun()

    if st.session_state.get("atlas_last_scan_error"):
        st.error(f"Live scan unavailable: {st.session_state['atlas_last_scan_error']}")
        st.caption(
            "The futures scan uses derivatives data only; it will not substitute spot candles. "
            "If the exchange endpoint is blocked, use the Nobitex scanner for spot research only."
        )

    optional_feed_errors = st.session_state.get("atlas_optional_feed_errors", {})
    if optional_feed_errors:
        st.warning(
            "Research scan completed with degraded auxiliary evidence. "
            "Affected specialists may return HOLD; risk remains blocked where required evidence is missing."
        )
        st.caption("Unavailable evidence: " + " | ".join(
            f"{name}: {detail}" for name, detail in sorted(optional_feed_errors.items())
        ))

    scan = st.session_state.get("atlas_last_scan")
    current_risk_report = st.session_state.get("atlas_futures_risk_report")
    current_mark_data = st.session_state.get("atlas_mark_price_data")
    try:
        chief_decision = build_chief_decision(
            scan,
            current_risk_report,
            current_mark_data,
        )
    except (TypeError, ValueError, AttributeError, OverflowError) as chief_error:
        # Any malformed downstream evidence fails closed; it never falls back to consensus.
        chief_decision = build_chief_decision(None, None, None)
        st.session_state["atlas_chief_intelligence_error"] = str(chief_error)
    else:
        st.session_state.pop("atlas_chief_intelligence_error", None)
    st.session_state["atlas_chief_decision"] = chief_decision
    prediction_journal_id = None
    target_signals_evaluated = 0
    if scan is not None:
        try:
            journal_store = SignalStore()
            prediction_journal_id = record_paper_candidate(
                scan, chief_decision, current_risk_report, store=journal_store
            )
            live_for_journal = st.session_state.get("atlas_live_candles", [])
            if live_for_journal:
                _journal_eval_key = (
                    str(scan.symbol), str(scan.timeframe),
                    live_for_journal[0].timestamp.isoformat(),
                    live_for_journal[-1].timestamp.isoformat(), len(live_for_journal),
                )
                if st.session_state.get("atlas_target_journal_eval_key") != _journal_eval_key:
                    target_signals_evaluated = evaluate_scan_targets(
                        scan, live_for_journal, store=journal_store
                    )
                    st.session_state["atlas_target_journal_eval_key"] = _journal_eval_key
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as journal_error:
            st.warning(
                f"Prediction journal update skipped: {type(journal_error).__name__}. "
                "The live research scan remains available."
            )

    if scan is not None:
        st.success(
            f"Executed {len(scan.agent_results)} specialist evaluations using "
            f"{scan.source.upper()} confirmed {scan.timeframe} candles."
        )
        live_candles = st.session_state.get("atlas_live_candles", [])
        if live_candles:
            chart_frame = pd.DataFrame(
                {
                    "time": [candle.timestamp for candle in live_candles],
                    "close": [float(candle.close) for candle in live_candles],
                }
            )
            st.markdown("### LIVE PRICE STRUCTURE")
            st.line_chart(chart_frame, x="time", y="close", height=230, width="stretch")
        metric_cols = st.columns(4)
        metric_cols[0].metric("Last price", f"{scan.latest_price:,.4f}")
        metric_cols[1].metric("RSI (14)", f"{scan.context['rsi']:.2f}")
        metric_cols[2].metric("ATR %", f"{scan.context['atr_pct']:.3f}%")
        metric_cols[3].metric("Data age", f"{scan.data_age_seconds:.0f}s")
        st.caption(
            f"{scan.symbol} | candle Tehran: {format_tehran(scan.latest_timestamp)} | source: {scan.source}"
        )
        if scan.data_quality.allowed:
            st.success("Market-data quality gate: PASS")
        else:
            st.warning("Market-data quality gate: HOLD | " + "; ".join(scan.data_quality.reasons))

        if scan.consensus.side.value == "HOLD":
            st.warning(
                "Agent consensus: HOLD. No paper entry is authorized. "
                + "; ".join(scan.consensus.reasons)
            )
        else:
            st.info(
                f"Weighted research consensus: {scan.consensus.side.value} "
                f"({scan.consensus.score:.1%} of directional evidence). This is not an order instruction."
            )

        st.markdown("### FINAL INDEPENDENT ADJUDICATOR")
        final = scan.final_decision
        final_cols = st.columns(4)
        final_cols[0].metric("Final selection", final.side)
        final_cols[1].metric("Status", final.status)
        final_cols[2].metric("Confidence (heuristic)", f"{final.confidence:.1%}")
        final_cols[3].metric("Saved history ID", scan.decision_history_id or "N/A")
        if prediction_journal_id is not None:
            st.caption(
                f"Prediction journal: recorded paper/research candidate #{prediction_journal_id}. "
                "TP1 and TP2 are stored independently; ETA is intentionally unscored until calibrated."
            )
        if target_signals_evaluated:
            st.caption(f"Target journal: evaluated {target_signals_evaluated} signal(s) using contiguous confirmed candles only.")
        elif chief_decision.status != "PAPER_CANDIDATE":
            st.caption("Prediction journal: no record ? final data, adjudication, scenario or Futures risk gate did not authorize a candidate.")
        st.caption(
            "This is a separate adjudicator that reviews all 15 specialist reports by evidence "
            "families and independently checks market context. It does not simply add votes and "
            "does not use the weighted orchestrator result as its decision input."
        )
        if final.reasoning:
            for reason in final.reasoning:
                st.caption(reason)
        if final.evidence_for:
            with st.expander("Final brain: supporting evidence", expanded=False):
                for item in final.evidence_for:
                    st.write("- " + item)
        if final.evidence_against:
            with st.expander("Final brain: conflicting evidence", expanded=False):
                for item in final.evidence_against:
                    st.write("- " + item)
        with st.expander("Final brain: all 15 specialist reports", expanded=False):
            st.dataframe(
                [
                    {
                        "Agent": row[0],
                        "Report": row[1],
                        "Score": row[2],
                        "Reasons": " | ".join(row[3]),
                    }
                    for row in final.report
                ],
                width="stretch",
                hide_index=True,
            )
        with st.expander("Decision history: recent snapshots", expanded=False):
            integrity = verify_history()
            if integrity["valid"] is True:
                st.success(
                    f"Journal integrity verified: {integrity['checked']} records in hash chain."
                )
            elif integrity["valid"] is False:
                st.error(
                    f"Journal integrity failure at record {integrity['broken_id']}: "
                    f"{integrity['reason']}"
                )
            else:
                st.info(
                    "Journal integrity chain is not initialized; the next saved scan initializes it."
                )
            history = recent_history(symbol=scan.symbol, limit=500)
            if history:
                import json

                st.dataframe(
                    [
                        {
                            "ID": row["id"],
                            "Time": row["timestamp"],
                            "Symbol": row["symbol"],
                            "TF": row["timeframe"],
                            "Price": row["price"],
                            "Final": json.loads(row["decision_json"]).get("side", "HOLD"),
                            "Status": json.loads(row["decision_json"]).get("status", ""),
                        }
                        for row in history
                    ],
                    width="stretch",
                    hide_index=True,
                )
                # Outcome diagnostics are descriptive, not simulated PnL.
                unique_records = {}
                for row in history:
                    try:
                        decision_payload = json.loads(row["decision_json"])
                        direction = str(decision_payload.get("side", "")).upper()
                        timestamp = datetime.fromisoformat(row["timestamp"])
                        price = float(row["price"])
                        if direction not in {"LONG", "SHORT"} or timestamp.tzinfo is None:
                            continue
                        record = DecisionRecord(
                            decision_id=int(row["id"]),
                            symbol=str(row["symbol"]),
                            timeframe=str(row["timeframe"]),
                            timestamp=timestamp,
                            price=price,
                            direction=direction,
                        )
                        unique_records[(record.symbol, record.timeframe, record.timestamp)] = record
                    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
                        continue
                validation_candles = st.session_state.get("atlas_live_candles", [])
                st.markdown("#### HISTORICAL DECISION OUTCOME")
                if unique_records and validation_candles:
                    try:
                        summaries = evaluate_decisions(
                            unique_records.values(),
                            {(scan.symbol, scan.timeframe): validation_candles},
                            horizons=(1, 4, 16),
                        )
                        st.dataframe(
                            [
                                {
                                    "Horizon (candles)": summary.horizon,
                                    "Matured samples": summary.samples,
                                    "Pending": summary.pending,
                                    "Directional accuracy": f"{summary.accuracy_pct:.1f}%",
                                    "95% Wilson lower bound": f"{summary.wilson_lower_pct:.1f}%",
                                    "Mean directed return": f"{summary.mean_return_pct:.3f}%",
                                    "Median directed return": f"{summary.median_return_pct:.3f}%",
                                    "Max DD diagnostic": f"{summary.max_drawdown_pct:.2f}%",
                                    "Mean MFE": (
                                        f"{sum(item.mfe_pct for item in summary.evaluations) / summary.samples:.3f}%"
                                        if summary.samples
                                        else "N/A"
                                    ),
                                    "Mean MAE": (
                                        f"{sum(item.mae_pct for item in summary.evaluations) / summary.samples:.3f}%"
                                        if summary.samples
                                        else "N/A"
                                    ),
                                }
                                for summary in summaries
                            ],
                            width="stretch",
                            hide_index=True,
                        )
                        st.caption(
                            "Uses strictly future candles from the currently cached scan only. "
                            "Duplicate decision timestamps are collapsed. Overlapping observations, "
                            "price-path diagnostics without fees/funding/slippage/fill assumptions; "
                            "not a backtest, probability or trading PnL."
                        )
                    except (ValueError, TypeError, OverflowError) as validation_error:
                        st.warning(f"Historical validation unavailable: {validation_error}")
                else:
                    st.info(
                        "Insufficient archived directional decisions or candle history to evaluate."
                    )
            else:
                st.info("No saved decision history yet.")
        st.warning(
            "The final brain is research-only. The existing paper-entry safety workflow and "
            "explicit user confirmation remain separate; final LONG/SHORT is not an order."
        )

        st.markdown("### ATLAS CHIEF INTELLIGENCE | FINAL DECISION")
        st.caption(
            "ACI is the final analytical layer. It independently requires all 15 named specialists, "
            "consensus/adjudicator/directional/strategy alignment, fresh exchange mark and tier risk, "
            "and net reward/risk after fee and slippage assumptions. It cannot authorize live execution."
        )
        aci = chief_decision
        aci_cols = st.columns(4)
        aci_cols[0].metric("ACI Recommendation", aci.recommendation)
        aci_cols[1].metric("ACI Status", aci.status)
        aci_cols[2].metric("Evidence strength", f"{aci.evidence_strength_score:.1%}")
        aci_cols[3].metric("Execution authorization", aci.execution_authorization)
        st.caption(aci.confidence_scope)
        st.caption(
            "BUY means LONG; SELL means SHORT. Net R/R assumes 0.05% fee and 0.05% "
            "slippage per side; actual execution costs may be higher."
        )
        if aci.status == "PAPER_CANDIDATE":
            levels = st.columns(4)
            levels[0].metric("ACI Entry", f"{aci.entry:,.8g}")
            levels[1].metric("ACI Stop Loss", f"{aci.stop_loss:,.8g}")
            levels[2].metric("ACI Take Profit", f"{aci.take_profit:,.8g}")
            levels[3].metric("Net R/R estimate", f"{aci.reward_risk_net_estimate:.2f}:1")
            sizing = st.columns(3)
            sizing[0].metric("Paper quantity", f"{aci.quantity:.8g}")
            sizing[1].metric("Fixed notional", f"{aci.notional:.4f} quote")
            sizing[2].metric("Risk at stop", f"{aci.risk_quote:.4f} quote")
            st.success(
                f"Paper candidate only. Generated {format_tehran(aci.generated_at)}; "
                f"expires {format_tehran(aci.expires_at)}. A fresh scan is required after expiry."
            )
            if aci.supporting_evidence:
                with st.expander("ACI supporting evidence", expanded=False):
                    for item in aci.supporting_evidence:
                        st.write("- " + item)
            if aci.conflicting_evidence:
                with st.expander("ACI conflicting evidence", expanded=False):
                    for item in aci.conflicting_evidence:
                        st.write("- " + item)
        else:
            st.error("ACI decision: " + aci.recommendation + " | " + aci.status)
            for blocker in aci.blockers:
                st.write("- " + blocker)
        if st.session_state.get("atlas_chief_intelligence_error"):
            st.caption(
                "ACI fail-closed diagnostic: "
                + str(st.session_state["atlas_chief_intelligence_error"])
            )

        st.markdown("### Trade plan | Entry / Stop-loss / Take-profit")
        directional = scan.directional_signal
        consensus_side = scan.consensus.side.value
        directional_side = directional.direction.value if directional.direction else "HOLD"
        plan_available = (
            scan.data_quality.allowed
            and directional.valid
            and directional.direction is not None
            and directional.entry_price > 0
            and directional.stop_loss is not None
            and directional.take_profit is not None
        )
        plan_aligned = (
            plan_available
            and consensus_side in {"LONG", "SHORT"}
            and consensus_side == directional_side
        )
        if plan_available:
            action_word = "BUY / LONG" if directional_side == "LONG" else "SELL / SHORT"
            p1, p2, p3, p4 = st.columns(4)
            p1.metric("Direction", action_word, f"Agreement: {scan.consensus.score:.1%}")
            p2.metric("Entry price", f"{directional.entry_price:,.8g}")
            p3.metric("Stop-loss", f"{directional.stop_loss:,.8g}")
            p4.metric("Take-profit", f"{directional.take_profit:,.8g}")
            stop_pct = (
                abs(directional.entry_price - directional.stop_loss) / directional.entry_price * 100
            )
            target_pct = (
                abs(directional.take_profit - directional.entry_price)
                / directional.entry_price
                * 100
            )
            st.caption(
                f"Stop distance: {stop_pct:.3f}% | Target distance: {target_pct:.3f}% | "
                f"Risk/reward: {target_pct / stop_pct:.2f}:1 | "
                f"Directional engine score: {directional.confidence:.1%}"
            )
            if directional_side == "SHORT":
                st.warning(
                    "SHORT plan: entry is a sell/short reference price, not a buy price. "
                    "Stop-loss is above entry; take-profit is below entry."
                )
            else:
                st.success(
                    "LONG plan: entry is a buy reference price. "
                    "Stop-loss is below entry; take-profit is above entry."
                )
            st.info(
                "These are research/paper reference levels calculated from the latest confirmed candle. "
                "They are not live orders or a guarantee of execution; re-scan before acting."
            )
            if not plan_aligned:
                st.warning(
                    f"Levels are informational only: consensus {consensus_side} conflicts with "
                    f"directional engine {directional_side}. No trade is authorized."
                )
        else:
            st.warning(
                f"Directional entry signal unavailable. Consensus: {consensus_side}; "
                f"directional engine: {directional_side}. Scenario levels above are reference-only; entry remains WAIT."
            )
            if directional.reasons:
                st.caption("Directional checks: " + "; ".join(directional.reasons))

        st.markdown("### Futures Strategy Engine | LONG / SHORT Scenarios")
        st.caption(
            "Independent of specialist consensus: ATR-based levels are calculated for both directions "
            "when market-data and volatility gates pass. Scenario levels do not authorize a trade."
        )
        if live_candles:
            try:
                scenarios = scan.scenarios or build_futures_scenarios(
                    live_candles,
                    data_valid=scan.data_quality.allowed,
                    parameters=RiskParameters(),
                )
                decision = scan.decision
                st.markdown(
                    f"**Setup state:** {scenarios.setup_status} | "
                    f"**Candidate:** {scenarios.setup_name}"
                )
                st.caption(
                    f"Unified decision currently reports strategy {decision.strategy_status}; "
                    "the scenario engine is not an order authorization."
                )
                if scenarios.candidate is not None:
                    st.info(
                        f"Candidate {scenarios.candidate.value} detected. Specialist consensus and "
                        "all separate authorization gates still must agree before paper entry."
                    )
                else:
                    st.warning(
                        "No confirmed strategy trigger. LONG and SHORT levels below are reference "
                        "scenarios only; Atlas remains WAIT."
                    )
                long_col, short_col = st.columns(2)
                for col, plan, title in (
                    (long_col, scenarios.long, "LONG scenario"),
                    (short_col, scenarios.short, "SHORT scenario"),
                ):
                    with col:
                        st.markdown(f"**{title} | {plan.status}**")
                        metrics = st.columns(3)
                        metrics[0].metric("Entry ref", f"{plan.entry:,.8g}")
                        metrics[1].metric("Stop-loss", f"{plan.stop_loss:,.8g}")
                        metrics[2].metric("TP1 (1R)", f"{plan.take_profit_1:,.8g}")
                        next_metrics = st.columns(3)
                        next_metrics[0].metric("TP2", f"{plan.take_profit_2:,.8g}")
                        next_metrics[1].metric("Quantity", f"{plan.quantity:.8g}")
                        next_metrics[2].metric("Risk at stop", f"{plan.risk_quote:.4f}")
                        st.caption(
                            f"ATR {plan.atr:.6g} | stop distance {plan.stop_distance_pct:.3f}% | "
                            f"R/R {plan.reward_risk:.2f}:1 | notional {plan.notional:.2f} | 1x"
                        )
                for note in scenarios.diagnostics:
                    st.caption(note)
            except ValueError as plan_error:
                st.warning(f"Strategy scenarios unavailable: {plan_error}")
        else:
            st.info("Fetch valid candles to calculate both futures scenarios.")
        st.markdown("### 15-SPECIALIST HISTORICAL REPLAY")
        st.caption(
            "OHLCV-only replay of the deterministic 15-agent logic. Historical order-book, OI, liquidation, funding, and sentiment inputs are not reconstructed here; this is not a complete agent replay or proof of profitability."
        )
        if live_candles and len(live_candles) >= 60:
            if st.button("RUN 15-AGENT CANDLE REPLAY", key="atlas_agent_replay", type="secondary"):
                with st.spinner("Replaying specialist consensus candle by candle..."):
                    try:
                        replay = run_agent_replay(
                            live_candles,
                            funding_rate_by_timestamp=st.session_state.get("atlas_funding_history"),
                        )
                        st.session_state["atlas_agent_replay_report"] = replay
                    except (ValueError, RuntimeError, ArithmeticError) as replay_error:
                        st.error(f"Agent replay failed: {replay_error}")
                        st.session_state.pop("atlas_agent_replay_report", None)
            saved_replay = st.session_state.get("atlas_agent_replay_report")
            if saved_replay is not None:
                replay_result = saved_replay.backtest
                replay_cols = st.columns(4)
                replay_cols[0].metric("Agent OOS-style trades", replay_result.trade_count)
                replay_cols[1].metric("Net PnL", f"{replay_result.net_pnl:.4f} quote")
                replay_cols[2].metric("Profit factor", f"{replay_result.profit_factor:.2f}")
                replay_cols[3].metric("Max drawdown", f"{replay_result.max_drawdown_pct:.2f}%")
                vote_cols = st.columns(3)
                vote_cols[0].metric("LONG consensus bars", saved_replay.long_consensus)
                vote_cols[1].metric("SHORT consensus bars", saved_replay.short_consensus)
                vote_cols[2].metric("HOLD / veto bars", saved_replay.hold_or_veto)
                st.caption(
                    f"Evaluated {saved_replay.evaluated_candles} candles with 15 specialists. Research-only, no orders."
                )
                stability = saved_replay.stability_report
                independence = saved_replay.independence_report
                if stability is not None:
                    st.markdown("#### Consensus Stability Diagnostics")
                    stability_cols = st.columns(4)
                    stability_cols[0].metric("Side switches", stability.side_switches)
                    stability_cols[1].metric("Switch rate", f"{stability.switch_rate:.1%}")
                    stability_cols[2].metric("Longest streak", stability.longest_directional_streak)
                    stability_cols[3].metric(
                        f"Recent {stability.recent_window}-bar stability",
                        f"{stability.recent_stability_score:.1%}",
                        stability.recent_dominant_side,
                    )
                    st.caption(
                        f"Directional bars: {stability.directional_bars}/{stability.total_bars}. "
                        "Switch rate is calculated across directional bars, skipping HOLD bars; "
                        "recent stability is the dominant-side share of directional votes in the window."
                    )
                if independence is not None:
                    st.markdown("#### Consensus Evidence Independence")
                    independence_cols = st.columns(4)
                    independence_cols[0].metric(
                        "Directional specialists", independence.directional_agents
                    )
                    independence_cols[1].metric(
                        "Evidence diversity", f"{independence.evidence_diversity_score:.1%}"
                    )
                    independence_cols[2].metric(
                        "Heuristic independence", f"{independence.independence_score:.1%}"
                    )
                    independence_cols[3].metric("Redundant pairs", independence.redundant_pairs)
                    st.caption(
                        "Families: "
                        + (", ".join(independence.evidence_families) or "none")
                        + ". Heuristic classification only; not measured statistical correlation."
                    )
                matrix = saved_replay.performance_matrix
                if matrix is not None:
                    st.markdown("#### Specialist Out-of-Sample Performance")
                    st.caption(
                        f"{matrix.total_observations} directional predictions evaluated after "
                        f"a {saved_replay.performance_horizon_candles}-candle forward horizon. "
                        "Flat outcomes are excluded. Research weights are informational only "
                        "and are not applied to consensus."
                    )
                    if matrix.rows:
                        st.dataframe(
                            [
                                {
                                    "Specialist": row.agent.replace("_", " ").title(),
                                    "Samples": row.samples,
                                    "Correct": row.correct,
                                    "Accuracy": f"{row.accuracy:.1%}",
                                    "95% Wilson lower bound": f"{row.lower_confidence_bound:.1%}",
                                    "Research weight": f"{row.research_weight:.3f}",
                                    "Sample eligible": row.eligible_for_weighting,
                                }
                                for row in matrix.rows
                            ],
                            width="stretch",
                            hide_index=True,
                        )
                    else:
                        st.info(
                            "No eligible directional specialist predictions were produced "
                            "for this replay window."
                        )
                    if matrix.regime_rows:
                        st.markdown("#### Specialist Performance by Market Regime")
                        st.caption(
                            "Regime labels are captured at prediction time. Each row is a "
                            "specialist/regime pair; small samples remain exploratory."
                        )
                        st.dataframe(
                            [
                                {
                                    "Specialist / Regime": row.agent,
                                    "Samples": row.samples,
                                    "Correct": row.correct,
                                    "Accuracy": f"{row.accuracy:.1%}",
                                    "95% Wilson lower bound": f"{row.lower_confidence_bound:.1%}",
                                    "Research weight": f"{row.research_weight:.3f}",
                                    "Sample eligible": row.eligible_for_weighting,
                                }
                                for row in matrix.regime_rows
                            ],
                            width="stretch",
                            hide_index=True,
                        )
        else:
            st.info("15-agent replay requires at least 60 confirmed candles.")

        st.markdown("### STRATEGY VALIDATION / HISTORICAL ROBUSTNESS")
        current_validation_key = (
            scan.symbol,
            scan.timeframe,
            len(live_candles),
            live_candles[-1].timestamp.isoformat() if live_candles else None,
        )
        if live_candles and len(live_candles) >= 300:
            st.caption(
                "Validation is expensive and runs only when explicitly requested. "
                "Use 600-1440 confirmed candles for a broader historical sample."
            )
            run_validation = st.button(
                "RUN HISTORICAL VALIDATION", key="atlas_run_validation", type="secondary"
            )
            if run_validation:
                with st.spinner(
                    "Running Walk-Forward, Monte Carlo and parameter robustness tests..."
                ):
                    try:
                        validation = validate_cached(
                            scan.symbol,
                            scan.timeframe,
                            live_candles,
                            st.session_state.get("atlas_funding_history"),
                        )
                        st.session_state["atlas_validation_report"] = validation
                        st.session_state["atlas_validation_key"] = current_validation_key
                    except (ValueError, RuntimeError, ArithmeticError) as validation_error:
                        st.error(f"Strategy validation could not complete: {validation_error}")
                        st.session_state.pop("atlas_validation_report", None)
                        st.session_state.pop("atlas_validation_key", None)
            saved_report = st.session_state.get("atlas_validation_report")
            saved_key = st.session_state.get("atlas_validation_key")
            if (
                saved_report is not None
                and saved_key
                and saved_key[:2] == current_validation_key[:2]
            ):
                render_validation_report(saved_report)
                if saved_key != current_validation_key:
                    st.warning(
                        "This report is based on an earlier candle snapshot. "
                        "Run validation again to refresh it."
                    )
                if saved_report.status != "PAPER_APPROVED":
                    st.warning(
                        "Candidate prices are research references only. "
                        "The strategy has not passed validation; do not trade it."
                    )
            else:
                st.info("No validation report for this symbol/timeframe yet. Run validation above.")
        else:
            st.warning(
                f"Validation requires at least 300 confirmed candles for two OOS windows; "
                f"currently available: {len(live_candles)}."
            )

        st.markdown("### STRATEGY LAB / LIVE SIGNAL COMPARISON")
        st.caption(
            "Four independent rule-based candidates are compared against the current snapshot. "
            "Confidence is a rule score, not a calibrated probability or evidence of positive expectancy. "
            "Historical edge is assessed separately by the Walk-Forward validation above."
        )
        regime_cols = st.columns(4)
        regime_cols[0].metric(
            "Market regime",
            str(scan.context.get("regime_detail", "unknown")).replace("_", " ").title(),
        )
        regime_cols[1].metric(
            "Volatility regime", str(scan.context.get("volatility_regime", "unknown")).title()
        )
        regime_cols[2].metric(
            "Bollinger width", f"{scan.context.get('bollinger_width_pct', 0):.2f}%"
        )
        regime_cols[3].metric("Squeeze", "YES" if scan.context.get("squeeze") else "NO")
        strategy_results = evaluate_strategy_suite(scan.context)
        st.dataframe(
            [
                {
                    "Strategy": result.strategy.replace("_", " ").title(),
                    "Side": result.side.value,
                    "Confidence": f"{result.confidence:.0%}",
                    "Regime": result.regime,
                    "Evidence": "; ".join(result.reasons),
                }
                for result in strategy_results
            ],
            width="stretch",
            hide_index=True,
        )
        st.markdown("#### Adaptive Strategy Horizon Policy")
        st.caption(
            "Holding and expiry windows are expressed in active-chart bars. These are "
            "unvalidated research priors, not target-arrival predictions or trade authorization. "
            "ETA remains uncalibrated until timestamped out-of-sample target-hit evidence exists."
        )
        horizon_regime = str(scan.context.get("regime_detail", "UNKNOWN")).upper()
        horizon_volatility = scan.context.get("volatility_ratio")
        horizon_volatility_state = str(scan.context.get("volatility_regime", "UNKNOWN"))
        horizon_rows = []
        for horizon_strategy in (
            "MICRO_SCALPING", "SCALPING", "INTRADAY", "MOMENTUM", "SWING", "POSITION"
        ):
            policy = build_horizon_policy(
                strategy=horizon_strategy,
                timeframe=scan.timeframe,
                regime=horizon_regime,
                data_quality_passed=bool(scan.data_quality.allowed),
                volatility_ratio=horizon_volatility,
                volatility_state=horizon_volatility_state,
            )
            horizon_rows.append({
                "Strategy": horizon_strategy.replace("_", " ").title(),
                "Min holding": f"{policy.min_holding_bars} bars / {policy.min_holding_seconds // 60} min",
                "Max holding": f"{policy.max_holding_bars} bars / {policy.max_holding_seconds // 60} min",
                "Expiry": f"{policy.expiry_bars} bars / {policy.expiry_seconds // 60} min",
                "Policy status": policy.status,
                "ETA calibrated": policy.eta_calibrated,
            })
        st.dataframe(horizon_rows, width="stretch", hide_index=True)
        st.markdown("#### Prediction & Target Timing Journal")
        try:
            signal_store = SignalStore()
            timing_metrics = signal_store.timing_stats()
            target_metrics = signal_store.target_timing_stats()
            journal_cols = st.columns(5)
            journal_cols[0].metric("Recorded predictions", timing_metrics["prediction_count"])
            journal_cols[1].metric("Timed target hits", timing_metrics["timed_target_hits"])
            journal_cols[2].metric("Late targets", timing_metrics["late"])
            journal_cols[3].metric("TP records", target_metrics["target_count"])
            mean_error = target_metrics["mean_absolute_time_error_seconds"]
            journal_cols[4].metric(
                "Mean absolute ETA error",
                f"{mean_error / 60:.1f} min" if mean_error is not None else "Not available",
            )
            st.caption(
                "Direction/trade outcomes and target timing are separate metrics. "
                "Timing remains unscored until an upstream estimator supplies a calibrated ETA window."
            )
            journal_rows = signal_store.history(limit=20)
            if journal_rows:
                st.dataframe(
                    [
                        {
                            "Symbol": row["symbol"], "TF": row["timeframe"],
                            "Side": row["side"], "Outcome": row["outcome"] or row["status"],
                            "Timing": row["temporal_status"],
                            "Elapsed (min)": round(row["target_elapsed_seconds"] / 60, 1)
                                if row["target_elapsed_seconds"] is not None else None,
                            "Time error (min)": round(row["temporal_error_seconds"] / 60, 1)
                                if row["temporal_error_seconds"] is not None else None,
                        }
                        for row in journal_rows
                    ],
                    width="stretch", hide_index=True,
                )
                target_rows = signal_store.recent_targets(limit=30)
                if target_rows:
                    st.caption("Target-level outcomes (TP1 / TP2 are evaluated independently)")
                    st.dataframe(
                        [
                            {
                                "Symbol": row["symbol"], "TF": row["timeframe"],
                                "Side": row["side"], "Target": row["target_key"],
                                "Price": row["target_price"], "Timing": row["temporal_status"],
                                "Elapsed (min)": round(row["elapsed_seconds"] / 60, 1)
                                    if row["elapsed_seconds"] is not None else None,
                                "ETA error (min)": round(row["temporal_error_seconds"] / 60, 1)
                                    if row["temporal_error_seconds"] is not None else None,
                            }
                            for row in target_rows
                        ],
                        width="stretch", hide_index=True,
                    )
            else:
                st.info(
                    "Journal database is ready but contains no recorded predictions. "
                    "The live signal producer has not yet been connected; no synthetic records are created."
                )
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as journal_error:
            st.warning(f"Prediction journal unavailable: {type(journal_error).__name__}")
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
        st.markdown("### SIGNAL CONFLICT & EARLY WARNING")
        prior_agents = st.session_state.get("atlas_early_warning_previous_agents")
        prior_regime = st.session_state.get("atlas_early_warning_previous_regime")
        warning_report = audit_early_warning(
            scan.agent_results,
            prior_results=prior_agents,
            current_regime=str(scan.context.get("regime_detail", "unknown")),
            prior_regime=prior_regime,
        )
        st.session_state["atlas_early_warning_previous_agents"] = scan.agent_results
        st.session_state["atlas_early_warning_previous_regime"] = str(
            scan.context.get("regime_detail", "unknown")
        )
        warn_cols = st.columns(5)
        warn_cols[0].metric("Severity", warning_report.severity)
        warn_cols[1].metric(
            "Participation",
            f"{warning_report.active_specialists}/{warning_report.expected_specialists}",
        )
        warn_cols[2].metric("Directional conflict", f"{warning_report.directional_conflict:.0%}")
        warn_cols[3].metric("Dominant share", f"{warning_report.dominant_share:.0%}")
        warn_cols[4].metric("Fragility", f"{warning_report.consensus_fragility:.0%}")
        for alert in warning_report.alerts:
            if warning_report.severity == "CRITICAL":
                st.error(alert)
            elif warning_report.severity == "WARNING":
                st.warning(alert)
            else:
                st.info(alert)
        st.caption(
            "Descriptive snapshot diagnostics; the prior comparison is session-local and may compare "
            "successive reruns. No alert is a prediction or trade authorization."
        )
        st.caption(
            f"LONG {warning_report.long_votes} | SHORT {warning_report.short_votes} | "
            f"HOLD {warning_report.hold_votes} | evidence weakening: "
            f"{'YES' if warning_report.confidence_weakening else 'NO'}"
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
        oi_change = scan.context.get("open_interest_change_pct")
        sentiment_obs = st.session_state.get("atlas_sentiment_observation")
        risk_tier = scan.context.get("exchange_risk_tier")
        extra_cols = st.columns(4)
        extra_cols[0].metric(
            "1H OI change", f"{oi_change:+.2f}%" if oi_change is not None else "Unavailable"
        )
        extra_cols[1].metric(
            "Global Fear & Greed",
            f"{sentiment_obs.value}/100" if sentiment_obs else "Unavailable",
            sentiment_obs.classification if sentiment_obs else "Global feed not available",
        )
        extra_cols[2].metric(
            "OKX risk tier", str(int(risk_tier)) if risk_tier is not None else "Unavailable"
        )
        extra_cols[3].metric(
            "Tier MMR",
            f"{scan.context['exchange_maintenance_margin_rate'] * 100:.3f}%"
            if "exchange_maintenance_margin_rate" in scan.context
            else "Unavailable",
        )
        if st.session_state.get("atlas_funding_symbol") == scan.symbol:
            funding_history = st.session_state.get("atlas_funding_history", {})
            funding_history_error = st.session_state.get("atlas_funding_history_error")
            if funding_history:
                st.caption(
                    f"Historical realized funding loaded: {len(funding_history)} settlement observations for {scan.symbol}."
                )
            elif funding_history_error:
                st.caption(
                    f"Historical funding unavailable (live funding rate remains available): {funding_history_error}"
                )
            else:
                st.caption(
                    f"No historical funding settlements returned for {scan.symbol}; current funding rate is still available."
                )
        position_risk = st.session_state.get("atlas_position_risk")
        if position_risk:
            liquidation_text = (
                f"{position_risk.estimated_liquidation_price:,.4f}"
                if position_risk.estimated_liquidation_price > 0
                else "no positive liquidation price under simplified 1x formula"
            )
            st.caption(
                f"Fixed-notional paper risk: {position_risk.risk_quote:.4f} quote units at stop; "
                f"theoretical liquidation {liquidation_text}; "
                f"distance {position_risk.liquidation_distance_pct:.3f}%; "
                f"MMR {position_risk.maintenance_margin_rate:.4%} from OKX tier {position_risk.risk_tier}. "
                "This is a formula estimate using exchange tier MMR, not an exchange liquidation quote."
            )
        mark_data = st.session_state.get("atlas_mark_price_data")
        mark_report = st.session_state.get("atlas_futures_risk_report")
        if mark_data:
            mark_cols = st.columns(3)
            mark_cols[0].metric("OKX Mark Price", f"{float(mark_data['mark_price']):,.6g}")
            mark_cols[1].metric(
                "Mark / liquidation buffer",
                f"{mark_report.liquidation_distance_pct:.2f}%"
                if mark_report and mark_report.liquidation_distance_pct is not None
                else "Unavailable",
            )
            mark_cols[2].metric(
                "Futures risk gate",
                mark_report.status if mark_report else "UNKNOWN",
            )
            st.caption(
                f"Mark source: {mark_data.get('source', 'unknown')} | timestamp: "
                f"{format_tehran(str(mark_data['timestamp'])) if mark_data.get('timestamp') else 'unknown'} | Tier source: OKX isolated public tiers. "
                "The risk gate requires a fresh mark (<=30s) and tiers (<=15m); it is paper-only."
            )
            if mark_report and not mark_report.allowed:
                st.error("Futures entry risk is BLOCKED: " + "; ".join(mark_report.reasons))
        else:
            st.warning(
                "Mark-price risk gate unavailable. Futures entry must remain blocked. "
                + str(st.session_state.get("atlas_mark_price_error") or "No fresh mark price.")
            )

        st.markdown("### FUTURES STRESS TEST | ISOLATED PAPER RESEARCH")
        st.caption(
            "Hypothetical sensitivity using OKX mark price when available, otherwise latest candle close. "
            "Not an exchange liquidation simulator; no orders are sent."
        )
        stress_leverage = st.selectbox(
            "Hypothetical isolated leverage",
            [1, 2, 3, 5, 10, 20],
            index=0,
            key="atlas_stress_leverage",
        )
        stress_snapshot_key = (
            scan.symbol,
            scan.timeframe,
            live_candles[-1].timestamp.isoformat() if live_candles else None,
            mark_data.get("timestamp") if mark_data else None,
            int(stress_leverage),
        )
        if st.button("RUN FUTURES STRESS SCENARIOS", key="atlas_run_futures_stress"):
            try:
                stress_directional = scan.directional_signal
                stress_entry = float(stress_directional.entry_price)
                stress_mark = (
                    float(mark_data["mark_price"]) if mark_data else float(scan.latest_price)
                )
                stress_quantity = 100.0 / stress_entry
                stress_mmr = float(scan.context["exchange_maintenance_margin_rate"])
                stress_results = [
                    run_futures_stress(
                        scenario,
                        direction=stress_directional.direction,
                        entry_price=stress_entry,
                        mark_price=stress_mark,
                        quantity=stress_quantity,
                        leverage=float(stress_leverage),
                        maintenance_margin_rate=stress_mmr,
                    )
                    for scenario in DEFAULT_FUTURES_STRESS_SCENARIOS
                ]
                st.session_state["atlas_futures_stress_results"] = stress_results
                st.session_state["atlas_futures_stress_key"] = stress_snapshot_key
            except (ValueError, KeyError, TypeError, ArithmeticError) as stress_error:
                st.error(f"Stress test could not complete: {stress_error}")
                st.session_state.pop("atlas_futures_stress_results", None)
                st.session_state.pop("atlas_futures_stress_key", None)
        saved_stress = st.session_state.get("atlas_futures_stress_results")
        saved_stress_key = st.session_state.get("atlas_futures_stress_key")
        if saved_stress and saved_stress_key == stress_snapshot_key:
            st.dataframe(
                [
                    {
                        "Scenario": row.scenario,
                        "Stressed mark": f"{row.stressed_mark:,.6g}",
                        "Gross PnL": f"{row.gross_pnl:+.4f}",
                        "Funding cost": f"{row.funding_cost:+.4f}",
                        "Fees": f"{row.estimated_fees:.4f}",
                        "Slippage": f"{row.estimated_slippage_cost:.4f}",
                        "Margin equity": f"{row.stressed_margin_equity:.4f}",
                        "Liquidation crossed": row.liquidation_breached,
                        "Loss / initial margin": f"{row.loss_pct_initial_margin:.2f}%",
                    }
                    for row in saved_stress
                ],
                hide_index=True,
                width="stretch",
            )
        elif saved_stress and saved_stress_key != stress_snapshot_key:
            st.warning("Stress results are from an earlier market snapshot or leverage. Run again.")

        st.info(
            "OKX supplies current and historical open interest, realized funding history, order-book "
            "depth, liquidation snapshots and public instrument risk tiers. Global Fear & Greed is "
            "market-wide, not symbol-specific. Wallet balances and account equity are never requested "
            "or passed to agents or sizing logic."
        )

    render_paper_trading_panel(
        scan=scan if scan is not None and scan.symbol == scan_symbol else None,
        current_symbol=scan_symbol,
        mark_data=st.session_state.get("atlas_mark_price_data"),
        risk_report=st.session_state.get("atlas_futures_risk_report"),
        candles=st.session_state.get("atlas_live_candles", []),
        chief_decision=chief_decision,
        monitor_enabled=run_scan or auto_analysis,
    )


render_live_research()

st.markdown(
    '<div class="panel-title">09 / ChartAnalyzer research bridge</div>', unsafe_allow_html=True
)
if not settings.chartanalyzer_enabled:
    st.info(
        "ChartAnalyzer bridge is disabled. Enable it in .env after starting the separate ChartAnalyzer API."
    )
else:
    ca = ChartAnalyzerClient(
        settings.chartanalyzer_base_url,
        timeout_seconds=settings.chartanalyzer_timeout_seconds,
        readonly_token=settings.chartanalyzer_readonly_token,
    )
    health = ca.health()
    if health.ok:
        st.success("ChartAnalyzer API is reachable | read-only connection.")
        version = health.payload.get("version", health.payload.get("app_version", "API online"))
        st.caption(f"Service: {settings.chartanalyzer_base_url} | {version}")
        if not settings.chartanalyzer_readonly_token:
            st.warning(
                "ChartAnalyzer read-only token is not configured. Set the same "
                "CHARTANALYZER_READONLY_TOKEN in Atlas and ATLAS_READONLY_TOKEN "
                "in ChartAnalyzer; protected derivatives requests remain disabled."
            )
        symbol = st.text_input("Futures research symbol", value="BTCUSDT", max_chars=24)
        if st.button(
            "Fetch derivatives overview",
            disabled=not symbol.strip() or not settings.chartanalyzer_readonly_token,
        ):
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


st.markdown(
    '<div class="panel-title">10 / Nobitex spot market scanner</div>', unsafe_allow_html=True
)
st.caption(
    "Public read-only spot market discovery. RLS and USDT turnover remain separate; "
    "scanner scores are relative research filters, not trade signals."
)
with st.form("nobitex_spot_scanner_form"):
    scanner_col1, scanner_col2, scanner_col3 = st.columns([1, 1, 1])
    with scanner_col1:
        nobitex_quote_filter = st.selectbox(
            "Quote currency", ["ALL", "RLS", "USDT"], key="nobitex_quote_filter"
        )
    with scanner_col2:
        nobitex_spread_limit = st.selectbox(
            "Maximum spread",
            [0.5, 1.0, 2.0, 5.0],
            index=2,
            format_func=lambda value: f"{value:.1f}%",
            key="nobitex_spread_limit",
        )
    with scanner_col3:
        nobitex_result_limit = st.selectbox(
            "Markets to display", [10, 20, 30, 50], index=1, key="nobitex_result_limit"
        )
    run_nobitex_scan = st.form_submit_button("SCAN NOBITEX SPOT MARKETS")
if run_nobitex_scan:
    try:
        with st.spinner("Fetching public Nobitex market statistics..."):
            nobitex_ranked = _cached_nobitex_spot_scan(500, float(nobitex_spread_limit))
        st.session_state["atlas_nobitex_scan"] = nobitex_ranked
        st.session_state["atlas_nobitex_scan_error"] = None
    except (NobitexMarketDataError, ValueError, RuntimeError) as nobitex_error:
        st.session_state["atlas_nobitex_scan_error"] = str(nobitex_error)
        st.session_state.pop("atlas_nobitex_scan", None)

nobitex_scan_error = st.session_state.get("atlas_nobitex_scan_error")
nobitex_ranked = st.session_state.get("atlas_nobitex_scan")
if nobitex_scan_error:
    st.warning(f"Nobitex market scan unavailable: {nobitex_scan_error}")
elif nobitex_ranked is not None:
    visible_markets = [
        market
        for market in nobitex_ranked
        if nobitex_quote_filter == "ALL" or market.quote_currency == nobitex_quote_filter
    ][: int(nobitex_result_limit)]
    rls_count = sum(market.quote_currency == "RLS" for market in visible_markets)
    usdt_count = sum(market.quote_currency == "USDT" for market in visible_markets)
    fx_rate = None
    fx_error = None
    if rls_count:
        try:
            fx_snapshot = _cached_ramzinex_usdt_irr_rate()
            fx_rate = Decimal(str(fx_snapshot["rate_irr_per_usdt"]))
        except (RamzinexMarketDataError, ValueError, RuntimeError, TypeError) as exc:
            fx_error = str(exc)
    scan_metrics = st.columns(5)
    scan_metrics[0].metric("Markets displayed", len(visible_markets))
    scan_metrics[1].metric("RLS markets", rls_count)
    scan_metrics[2].metric("USDT markets", usdt_count)
    scan_metrics[3].metric("USDT / IRR rate", f"{fx_rate:,.0f} IRR" if fx_rate else "Unavailable")
    scan_metrics[4].metric("Data source", "NOBITEX API")
    if rls_count and fx_error:
        st.warning(
            f"USD-equivalent display unavailable: Ramzinex FX quote could not be verified ({fx_error}). Native RLS values are retained."
        )
    elif fx_rate:
        st.caption(
            f"USD-equivalent calculations use Ramzinex USDT/IRR public spot as a proxy (1 USDT ≈ 1 USD; not a guaranteed USD exchange rate). Rate timestamp: {fx_snapshot['fetched_at']}."
        )
    if visible_markets:
        st.dataframe(
            [
                {
                    "Rank": index,
                    "Symbol": market.symbol,
                    "Quote unit": market.price_unit,
                    "Last price (native)": f"{market.price:,.8g} {market.quote_currency}",
                    "Last price (USD equiv., RLS only)": (
                        f"${float(convert_rial_to_usd_equivalent(market.price, fx_rate).usd_equivalent):,.6g}"
                        if market.quote_currency == "RLS" and fx_rate
                        else "N/A"
                    ),
                    "24h change": f"{market.change_24h_pct:+.2f}%",
                    "Base volume": f"{market.volume_base_24h:,.4g}",
                    "Quote turnover (native unit)": f"{market.volume_quote_24h:,.4g} {market.quote_currency}",
                    "24h turnover (USD equiv., RLS only)": (
                        f"${float(convert_rial_to_usd_equivalent(market.volume_quote_24h, fx_rate).usd_equivalent):,.2f}"
                        if market.quote_currency == "RLS" and fx_rate
                        else "N/A"
                    ),
                    "Spread": f"{market.spread_pct:.3f}%",
                    "Trend": market.trend,
                    "Research score": f"{market.score:.1f}/100",
                }
                for index, market in enumerate(visible_markets, start=1)
            ],
            width="stretch",
            hide_index=True,
        )
        st.caption(
            "Scores rank liquidity/activity/spread heuristics within the returned market set. "
            "They are not probabilities, forecasts, or entry authorization. "
            "RLS and USDT turnover are not directly comparable."
        )
    else:
        st.info("No markets match the selected quote-currency filter.")
else:
    st.info("Run the scanner to load Nobitex spot markets. No background polling is performed.")


st.markdown("#### ZEC / RIAL MARKET SIZING")
st.caption(
    "این محاسبه‌گر فقط داده عمومی بازار اسپات نوبیتکس را می‌خواند. "
    "بودجه را به تومان وارد کن؛ قیمت خرید از بهترین Ask جفت ZECIRT گرفته می‌شود. "
    "هیچ سفارشی ثبت نمی‌شود."
)
zec_budget_toman = st.number_input(
    "بودجه موردنظر (تومان)",
    min_value=10_000,
    max_value=10_000_000_000,
    value=1_000_000,
    step=100_000,
    key="atlas_zec_budget_toman",
)
if st.button("محاسبه مقدار ZEC در بازار ریالی نوبیتکس", key="atlas_calc_zec_rial"):
    try:
        zec_irt = _cached_nobitex_ticker("ZECIRT")
        st.session_state["atlas_zec_irt_ticker"] = zec_irt
        st.session_state.pop("atlas_zec_irt_error", None)
    except (NobitexMarketDataError, ValueError, RuntimeError) as exc:
        st.session_state.pop("atlas_zec_irt_ticker", None)
        st.session_state["atlas_zec_irt_error"] = str(exc)
    try:
        usdt_irt = _cached_nobitex_ticker("USDTIRT")
        st.session_state["atlas_usdt_irt_ticker"] = usdt_irt
        st.session_state.pop("atlas_usdt_irt_error", None)
    except (NobitexMarketDataError, ValueError, RuntimeError) as exc:
        st.session_state.pop("atlas_usdt_irt_ticker", None)
        st.session_state["atlas_usdt_irt_error"] = str(exc)
    try:
        zec_usdt = _cached_nobitex_ticker("ZECUSDT")
        st.session_state["atlas_zec_usdt_ticker"] = zec_usdt
        st.session_state.pop("atlas_zec_usdt_error", None)
    except (NobitexMarketDataError, ValueError, RuntimeError) as exc:
        st.session_state.pop("atlas_zec_usdt_ticker", None)
        st.session_state["atlas_zec_usdt_error"] = str(exc)

zec_irt = st.session_state.get("atlas_zec_irt_ticker")
zec_irt_error = st.session_state.get("atlas_zec_irt_error")
usdt_irt = st.session_state.get("atlas_usdt_irt_ticker")
zec_usdt = st.session_state.get("atlas_zec_usdt_ticker")
if zec_irt_error:
    st.warning(
        "جفت مستقیم ZECIRT در نوبیتکس در دسترس نیست؛ بنابراین محاسبه مقدار قابل معامله "
        "در بازار ریالی متوقف شد. قیمت مصنوعی حاصل از ضرب بازار USDT جایگزین دفتر سفارش "
        "جفت ریالی نمی‌شود."
    )
    st.caption(f"جزئیات منبع: {zec_irt_error}")
elif zec_irt:
    try:
        estimate = estimate_rial_spot_buy(zec_budget_toman, zec_irt["best_ask"])
        rial_cols = st.columns(6)
        rial_cols[0].metric("Best ask / IRR", f"{float(zec_irt['best_ask']):,.0f} ریال")
        rial_cols[1].metric("Best ask / Toman", f"{float(zec_irt['best_ask']) / 10:,.0f} تومان")
        _zec_usd_equiv = (
            convert_rial_to_usd_equivalent(zec_irt["best_ask"], _dashboard_fx_rate)
            if _dashboard_fx_rate
            else None
        )
        rial_cols[2].metric(
            "Ask USD-equiv.",
            f"${float(_zec_usd_equiv.usd_equivalent):,.6g}" if _zec_usd_equiv else "N/A",
        )
        rial_cols[3].metric("Approx. ZEC quantity", f"{float(estimate.quantity):,.8f}")
        rial_cols[4].metric("Budget / Toman", f"{zec_budget_toman:,.0f} تومان")
        _zec_budget_usd = (
            convert_rial_to_usd_equivalent(
                Decimal(str(zec_budget_toman)) * Decimal(10), _dashboard_fx_rate
            )
            if _dashboard_fx_rate
            else None
        )
        rial_cols[5].metric(
            "Budget USD-equiv.",
            f"${float(_zec_budget_usd.usd_equivalent):,.2f}" if _zec_budget_usd else "N/A",
        )
        _zec_spread_rial = Decimal(str(zec_irt["best_ask"])) - Decimal(str(zec_irt["best_bid"]))
        _zec_spread_pct = _zec_spread_rial / Decimal(str(zec_irt["best_ask"])) * Decimal(100)
        st.caption(
            f"Gross estimated cost: {float(estimate.estimated_cost_rial) / 10:,.0f} Toman | "
            f"Bid/Ask spread: {_zec_spread_rial:,.0f} IRR ({_zec_spread_pct:.4f}%) | "
            f"FX snapshot: {_dashboard_fx['fetched_at'] if _dashboard_fx else 'Unavailable'} | "
            f"Ticker fetched: {format_tehran(zec_irt['fetched_at'])} | "
            "USD-equivalent is display-only, based on Ramzinex USDT/IRR proxy."
        )
        st.warning(
            "این عدد تخمین قبل از کارمزد و لغزش قیمت است؛ عمق کامل دفتر سفارش، حداقل مقدار/گام سفارش "
            "و کارمزد حساب در این محاسبه لحاظ نشده‌اند. برای سفارش واقعی کافی نیست."
        )
        if usdt_irt and zec_usdt:
            synthetic = float(zec_usdt["last_price"]) * float(usdt_irt["last_price"])
            st.caption(
                f"مرجع تبدیل غیرقابل‌اجرا: ZECUSDT × USDTIRT ≈ {synthetic:,.0f} ریال "
                f"({synthetic / 10:,.0f} تومان) برای هر ZEC. "
                "این مرجع جایگزین قیمت/نقدشوندگی مستقیم ZECIRT نیست."
            )
    except (KeyError, TypeError, ValueError, ArithmeticError) as calc_error:
        st.error(f"محاسبه قیمت ریالی نامعتبر بود: {calc_error}")
else:
    st.info("برای دریافت قیمت ریالی زکَش و محاسبه مقدار، دکمه محاسبه را بزن.")

st.markdown('<div class="panel-title">10 / Bybit public market data</div>', unsafe_allow_html=True)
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

    @st.cache_data(ttl=300, show_spinner=False)
    def _available_bybit_symbols(category: str) -> list[str]:
        return BybitMarketDataProvider(market_type=category).fetch_available_symbols()

    submitted = False
    symbol = ""
    timeframe = "15m"
    candle_limit = 100
    try:
        bybit_symbols = _available_bybit_symbols(market_type)
        bybit_symbols_note = f"{len(bybit_symbols)} active {market_type} USDT markets loaded."
    except BybitMarketDataError as symbol_error:
        # No exchange listing assumptions when live instrument discovery is blocked.
        bybit_symbols = []
        bybit_symbols_note = (
            f"Live {market_type} market list unavailable; data fetch is disabled. {symbol_error}"
        )

    if not bybit_symbols:
        st.error(bybit_symbols_note)
        st.info(
            "A confirmed live Bybit instrument list is required. No fallback symbols are displayed."
        )
    else:
        bybit_default_index = bybit_symbols.index("BTCUSDT") if "BTCUSDT" in bybit_symbols else 0
        with st.form("bybit_ohlcv_form"):
            symbol = st.selectbox(
                "Atlas research / market data",
                bybit_symbols,
                index=bybit_default_index,
                format_func=lambda item: f"{item.removesuffix('USDT')} / USDT",
                key="atlas_bybit_scan_symbol",
            )
            timeframe = st.selectbox("Timeframe", ["1m", "5m", "15m", "1h", "4h", "1d"])
            candle_limit = st.number_input("Candles", min_value=10, max_value=500, value=100)
            submitted = st.form_submit_button("Fetch public candles")
    st.caption(bybit_symbols_note)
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
                            "time_tehran": format_tehran(candle.timestamp),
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
        if market_type == "linear":
            try:
                from atlas.market_data.bybit_snapshot import BybitSnapshotAssembler

                snapshot = BybitSnapshotAssembler(bybit).fetch(symbol, timeframe, int(candle_limit))
                st.markdown("**VALIDATED LINEAR FUTURES SNAPSHOT**")
                snapshot_cols = st.columns(5)
                snapshot_cols[0].metric("Mark price", f"{snapshot.mark_price:,.8g}")
                snapshot_cols[1].metric("Index price", f"{snapshot.index_price:,.8g}")
                snapshot_cols[2].metric(
                    "Funding rate", f"{float(snapshot.funding_rate) * 100:.5f}%"
                )
                snapshot_cols[3].metric("Open interest", f"{snapshot.open_interest:,.6g}")
                snapshot_cols[4].metric(
                    "Snapshot time (Tehran)", format_tehran(snapshot.observed_at, "%H:%M:%S")
                )
                st.info(
                    f"Snapshot gate: PASS | Source: Bybit linear | "
                    f"Exchange risk tiers: {len(snapshot.risk_tiers)} | "
                    "Risk report and paper execution authorization remain separate gates."
                )
            except (BybitMarketDataError, ValueError, KeyError, TypeError) as snapshot_error:
                st.warning(
                    f"Coherent futures snapshot rejected: {snapshot_error}. Analysis gate remains blocked."
                )
st.caption(
    "Data is for research only. No signals are authorized by this display; "
    "freshness and instrument support must be checked by downstream gates."
)

st.markdown(
    '<div class="footerline">ATLAS TRADING AI | INTELLIGENCE BEFORE EXECUTION | RESEARCH / BACKTEST / PAPER ONLY</div>',
    unsafe_allow_html=True,
)
