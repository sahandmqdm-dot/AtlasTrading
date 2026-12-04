"""Optional Streamlit regime diagnostics and closed-candle session producer."""
from __future__ import annotations

from datetime import datetime, timezone
import pandas as pd
import streamlit as st

from atlas.analysis.regime_intelligence import RegimeIntelligencePipeline


_INTERVAL_SECONDS={"5m":300,"15m":900,"1h":3600,"4h":14400,"1d":86400}


def _field(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def render_regime_intelligence_panel() -> dict:
    st.markdown('<div class="panel-title">12 / Regime intelligence monitor</div>', unsafe_allow_html=True)
    report=st.session_state.get("atlas_regime_intelligence_report")
    conflict=st.session_state.get("atlas_regime_conflict_report")
    reliability=st.session_state.get("atlas_agent_regime_reliability_report")
    if report is None and conflict is None and reliability is None:
        st.info("Regime intelligence is waiting for actual analysis reports. This panel does not fetch candles or create synthetic reports.")
        st.caption("Research diagnostics only | No execution permissions")
        return {"status":"WAITING_FOR_REPORTS","execution_enabled":False,"advisory_only":True}
    result={"status":"AVAILABLE","execution_enabled":False,"advisory_only":True}
    if report is not None:
        raw=_field(report,"raw_regime","UNKNOWN")
        stable=_field(report,"stable_regime","UNKNOWN")
        candidate=_field(report,"candidate_regime")
        count=_field(report,"candidate_confirmations",0)
        stability=_field(report,"stability")
        st.markdown("**Regime State**")
        a,b,c=st.columns(3)
        a.metric("Raw regime",str(raw))
        b.metric("Confirmed",str(stable))
        c.metric("Candidate",str(candidate or "None"))
        st.caption(f"Candidate confirmations: {count}")
        if stability is not None:
            x,y,z=st.columns(3)
            x.metric("Stability status",str(_field(stability,"status","UNKNOWN")))
            y.metric("Stability score",f"{float(_field(stability,'stability_score',0)):.2f}")
            z.metric("Transitions",str(_field(stability,"transition_count",0)))
        gate=_field(report,"research_gate")
        if gate is not None:
            st.markdown("**Regime Research Gate**")
            st.metric("Research status",str(_field(gate,"status","UNKNOWN")))
            st.caption("Research eligibility only; live execution is never authorized by this gate.")
            for reason in (_field(gate,"reasons",()) or ()):
                st.warning(str(reason))
        for warning in (_field(report,"warnings",()) or ()):
            st.warning(str(warning))
    if conflict is not None:
        st.markdown("**Multi-timeframe Conflict**")
        x,y,z=st.columns(3)
        x.metric("Conflict score",str(_field(conflict,"conflict_score","N/A")))
        y.metric("Status",str(_field(conflict,"status","UNKNOWN")))
        z.metric("Direction bias",str(_field(conflict,"direction_bias","UNKNOWN")))
        for warning in (_field(conflict,"warnings",()) or ()):
            st.warning(str(warning))
        rows=_field(conflict,"per_timeframe",()) or ()
        if rows:
            st.dataframe([{"timeframe":r[0],"regime":r[1],"confidence":r[2],"direction":r[3]} for r in rows],use_container_width=True,hide_index=True)
    if reliability is not None:
        st.markdown("**Agent Regime Reliability**")
        rows=_field(reliability,"rows",()) or ()
        if rows:
            st.dataframe([{"agent/regime":_field(row,"agent_regime",""),"samples":_field(row,"samples",0),"accuracy":_field(row,"accuracy",None),"Wilson LCB":_field(row,"wilson_lcb",None),"classification":_field(row,"classification","UNKNOWN")} for row in rows],use_container_width=True,hide_index=True)
        st.caption("Reliability labels are research diagnostics and do not adjust signal weights.")
    st.caption("Advisory only | Live execution disabled")
    return result


def update_regime_report_from_candles(session_state, candles, timeframe: str, *, now: datetime | None = None) -> dict:
    """Update a persisted pipeline using candles whose close time has elapsed."""
    if timeframe not in _INTERVAL_SECONDS:
        return {"status":"INVALID_TIMEFRAME","advisory_only":True}
    if now is None:
        now=datetime.now(timezone.utc)
    if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:
        return {"status":"INVALID_TIMESTAMP","advisory_only":True}
    interval=_INTERVAL_SECONDS[timeframe]
    rows=[]
    try:
        for candle in candles or []:
            timestamp=candle.timestamp
            if not isinstance(timestamp,datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
                continue
            if timestamp.timestamp()+interval>now.timestamp():
                continue
            rows.append({"timestamp":timestamp,"high":float(candle.high),"low":float(candle.low),"close":float(candle.close)})
        rows.sort(key=lambda r:r["timestamp"])
    except (AttributeError,TypeError,ValueError,OverflowError):
        session_state.pop("atlas_regime_intelligence_report",None)
        return {"status":"INVALID_DATA","reason":"malformed candle input","advisory_only":True}
    if len({r["timestamp"] for r in rows})!=len(rows):
        session_state.pop("atlas_regime_intelligence_report",None)
        return {"status":"INVALID_DATA","reason":"duplicate candle timestamps","advisory_only":True}
    if len(rows)<60:
        session_state.pop("atlas_regime_intelligence_report",None)
        return {"status":"INSUFFICIENT_CLOSED_CANDLES","closed_candles":len(rows),"advisory_only":True}
    frame=pd.DataFrame(rows)
    pipeline=session_state.get("atlas_regime_intelligence_pipeline")
    if not isinstance(pipeline,RegimeIntelligencePipeline) or session_state.get("atlas_regime_pipeline_timeframe")!=timeframe:
        pipeline=RegimeIntelligencePipeline(initial_regime="TRANSITION",confirmations=3,min_confidence=0.5,stability_window=20,max_gap_seconds=interval*3)
        session_state["atlas_regime_intelligence_pipeline"]=pipeline
        session_state["atlas_regime_pipeline_timeframe"]=timeframe
    close_timestamp=datetime.fromtimestamp(rows[-1]["timestamp"].timestamp()+interval,tz=timezone.utc)
    try:
        report=pipeline.evaluate(frame,close_timestamp)
    except (TypeError,ValueError,KeyError,OverflowError):
        session_state.pop("atlas_regime_intelligence_report",None)
        return {"status":"INVALID_DATA","reason":"regime detector rejected candles","advisory_only":True}
    session_state["atlas_regime_intelligence_report"]=report
    session_state["atlas_regime_intelligence_closed_candles"]=len(rows)
    session_state["atlas_regime_intelligence_last_closed_at"]=close_timestamp.isoformat()
    return {"status":"AVAILABLE","closed_candles":len(rows),"last_closed_at":close_timestamp.isoformat(),"report":report,"advisory_only":True}
