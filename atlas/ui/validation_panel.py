from __future__ import annotations

import hashlib
import json

import streamlit as st

from atlas.backtesting.validation import ValidationReport, validate_strategy
from atlas.market_data.base import OHLCV


def validation_cache_key(
    symbol: str,
    timeframe: str,
    candles: list[OHLCV],
    funding_rate_by_timestamp: dict[str, float] | None = None,
) -> str:
    payload = [
        symbol,
        timeframe,
        [
            (
                c.timestamp.isoformat(),
                str(c.open),
                str(c.high),
                str(c.low),
                str(c.close),
                str(c.volume),
            )
            for c in candles
        ],
        sorted((funding_rate_by_timestamp or {}).items()),
    ]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


@st.cache_data(ttl=900, show_spinner=False)
def _cached_validation(
    key: str, candles: list[OHLCV], funding_rate_by_timestamp: dict[str, float] | None
) -> ValidationReport:
    # key binds the cache to symbol/timeframe and exact candle contents.
    return validate_strategy(
        candles,
        train_size=180,
        test_size=60,
        monte_carlo_runs=2000,
        min_trades=100,
        funding_rate_by_timestamp=funding_rate_by_timestamp,
    )


def validate_cached(
    symbol: str,
    timeframe: str,
    candles: list[OHLCV],
    funding_rate_by_timestamp: dict[str, float] | None = None,
) -> ValidationReport:
    key = validation_cache_key(symbol, timeframe, candles, funding_rate_by_timestamp)
    return _cached_validation(key, candles, funding_rate_by_timestamp)


def render_validation_report(report: ValidationReport) -> None:
    color = {"PAPER_APPROVED": "success", "RESEARCH": "warning"}.get(report.status, "error")
    getattr(st, color)(
        f"Strategy validation status: {report.status} — Score {report.validation_score:.0f}/100"
    )
    if report.reasons:
        st.write("Validation gates:")
        for reason in report.reasons:
            st.write(f"- {reason}")
    cols = st.columns(4)
    cols[0].metric(
        "OOS trades",
        report.walk_forward.trade_count,
        f"{report.total_windows} WF windows; {report.positive_windows} profitable",
    )
    cols[1].metric("Walk-forward PF", f"{report.walk_forward.profit_factor:.2f}")
    cols[2].metric("OOS net PnL", f"{report.walk_forward.net_pnl:.4f} quote units")
    cols[3].metric("OOS max DD", f"{report.walk_forward.max_drawdown_pct:.2f}%")
    cols2 = st.columns(3)
    cols2[0].metric("Monte Carlo median", f"{report.monte_carlo_median_return_pct:.2f}%")
    cols2[1].metric("MC loss probability", f"{report.monte_carlo_loss_probability_pct:.1f}%")
    cols2[2].metric("MC 95th percentile DD", f"{report.monte_carlo_dd95_pct:.2f}%")
    st.metric(
        "Funding-history coverage",
        f"{report.funding_coverage_pct:.1f}%",
        f"{report.funding_observations} settlement timestamps matched",
    )
    st.caption(
        "Validation scope: the candle-based EMA/momentum baseline only. Historical replay does not "
        "include the full 15-agent consensus or historical order-book, open-interest, liquidation, "
        "sentiment and exchange-tier inputs. PAPER_APPROVED applies only to this baseline and "
        "permits paper testing, never live trading."
    )
    st.dataframe(
        [
            {"ATR stop": stop, "Reward/Risk": rr, "OOS Profit factor": round(pf, 3)}
            for stop, rr, pf in report.parameter_stability
        ],
        hide_index=True,
        width="stretch",
    )
