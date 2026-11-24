"""Atlas Trading AI — research-only dashboard."""

import streamlit as st

from atlas.config import settings
from atlas.safety import live_execution_check

st.set_page_config(page_title="Atlas Trading AI", page_icon="📈", layout="wide")

st.title("Atlas Trading AI")
st.caption("Futures research • Market analytics • Backtesting • Paper simulation")

settings.validate()

left, right = st.columns(2)
with left:
    st.metric("Environment", settings.app_env.upper())
    st.metric("Market data provider", settings.market_data_provider)
with right:
    st.metric("Execution mode", "DRY RUN")
    st.metric("Live trading", "DISABLED")

st.warning(
    "Research and simulation only. Live order execution is not implemented and is prohibited."
)

st.subheader("System safety")
check = live_execution_check()
st.error("Live execution gate: BLOCKED")
for reason in check.reasons:
    st.write(f"- {reason}")

st.subheader("Project status")
st.info(
    "Foundation initialized. Provider adapters, validated indicators, scanner, "
    "risk engine, backtesting, and paper ledger are planned next."
)
