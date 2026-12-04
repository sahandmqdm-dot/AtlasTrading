"""Bridge validated advisory pilot reports into PredictionJournal; never touches execution."""
from __future__ import annotations
from datetime import UTC, datetime
from typing import Iterable
from atlas.ai.prediction_journal import PredictionJournal




def classify_regime(context: dict) -> str:
    """Classify only explicit supplied regime fields; unknown remains UNKNOWN."""
    market=context.get('market_context',context) if isinstance(context,dict) else {}
    if not isinstance(market,dict): return 'UNKNOWN'
    vol=str(market.get('volatility_regime','')).strip().lower()
    if vol in {'high','high_volatility','volatile','extreme'}: return 'HIGH_VOLATILITY'
    raw=market.get('market_regime',market.get('regime_detail',market.get('regime','')) )
    value=str(raw).strip().lower()
    if value in {'trend','trending','uptrend','downtrend','breakout','bull','bear','trending_up','trending_down','trending_uptrend','trending_downtrend'} or value.startswith('trending_'): return 'TREND'
    if value in {'range','ranging','sideways','volatile_range','consolidation','range_or_unclear','volatility_compression'}: return 'RANGE'
    if value in {'high_volatility','high volatility','volatile','extreme','volatility_expansion'}: return 'HIGH_VOLATILITY'
    return 'UNKNOWN'


def record_pilot_result(journal: PredictionJournal, result, *, context: dict,
                       entry_close: float, horizons: Iterable[int] = (1, 4, 12)) -> list[str]:
    """Persist specialist and commander reports for explicit candle horizons.

    Call only after the caller has verified context freshness and entry price provenance.
    Reports are stored as research observations, not trade orders.
    """
    if getattr(result, "status", None) != "complete":
        raise ValueError("incomplete pilot result is not journaled")
    if getattr(result, "execution_authorized", True) is not False:
        raise ValueError("pilot result must remain advisory-only")
    as_of = datetime.fromisoformat(result.as_of.replace("Z", "+00:00"))
    created_ms = int(as_of.timestamp() * 1000)
    created_sec = created_ms // 1000
    reports = list(result.reports)
    if result.commander is not None:
        reports.append(result.commander)
    normalized_horizons=[]
    for horizon in horizons:
        if isinstance(horizon,bool) or not isinstance(horizon,int) or not 1<=horizon<=10000:
            raise ValueError("horizons must be integers in 1..10000")
        if horizon not in normalized_horizons: normalized_horizons.append(horizon)
    if not normalized_horizons: raise ValueError("at least one horizon is required")
    ids=[]
    for report in reports:
        advice=report.advice
        for horizon in normalized_horizons:
            ids.append(journal.record(
                symbol=result.symbol, timeframe=result.timeframe, horizon_bars=int(horizon),
                agent=report.agent, provider=report.provider, model=report.model,
                side=advice.side, confidence=advice.confidence, entry_close=entry_close,
                context=context, summary=advice.summary, evidence=advice.evidence,
                limitations=advice.limitations, regime=classify_regime(context), created_ts=created_sec, created_ts_ms=created_ms,
            ))
    return ids


def record_market_scan(journal: PredictionJournal, scan, *,
                       horizons: Iterable[int] = (1, 4, 12),
                       recorded_at: datetime | None = None) -> list[str]:
    """Journal one validated deterministic multi-agent scan per source candle.

    This records forecasts only. It never writes orders, positions, or risk state.
    Repeated API requests for the same closed candle are deduplicated by the
    source-candle key in PredictionJournal.
    """
    from math import isfinite

    if not getattr(getattr(scan, "data_quality", None), "allowed", False):
        raise ValueError("market scan failed data-quality gate; forecasts not journaled")
    if getattr(scan, "audit", None) is None:
        raise ValueError("market scan has no audit envelope")
    if getattr(scan, "source", None) not in {"bitget:usdt_futures", "okx:swap", "bybit:linear", "bitget", "okx", "bybit"}:
        raise ValueError("unverified futures source; forecasts not journaled")
    timestamp = scan.latest_timestamp
    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("scan candle timestamp must be timezone-aware")
    as_of = recorded_at or datetime.now(UTC)
    if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("recorded_at must be timezone-aware")
    as_of = as_of.astimezone(UTC)
    source_candle_ms = int(timestamp.timestamp() * 1000)
    created_ms = int(as_of.timestamp() * 1000)
    interval_ms = {
        "5m": 300_000, "15m": 900_000, "1h": 3_600_000,
        "4h": 14_400_000, "1d": 86_400_000,
    }.get(str(scan.timeframe))
    if interval_ms is None or source_candle_ms <= 0 or source_candle_ms % interval_ms:
        raise ValueError("scan candle timestamp is unsupported or not timeframe-aligned")
    if created_ms < source_candle_ms + interval_ms:
        raise ValueError("scan candle is not yet fully closed at prediction time")
    normalized_horizons: list[int] = []
    for horizon in horizons:
        if isinstance(horizon, bool) or not isinstance(horizon, int) or not 1 <= horizon <= 10000:
            raise ValueError("horizons must be integers in 1..10000")
        if horizon not in normalized_horizons:
            normalized_horizons.append(horizon)
    if not normalized_horizons:
        raise ValueError("at least one horizon is required")

    model = str(scan.audit.engine_version)
    provider = str(scan.source)
    context = {
        "market_context": dict(scan.context),
        "audit_run_id": str(scan.audit.run_id),
        "audit_input_sha256": str(scan.audit.input_sha256),
        "audit_output_sha256": str(scan.audit.output_sha256),
        "source_candle_ts_ms": source_candle_ms,
        "forecast_semantics": "directional close-to-close forecast; not a trade or PnL",
    }
    regime = classify_regime(context)
    limitations = [
        "research-only forecast; no execution authority",
        "specialist score is heuristic and not a calibrated probability",
        "outcome is directional candle-close return, not net trading PnL",
        "fees, funding, spread, slippage and latency are not included",
    ]
    reports: list[tuple[str, str, float, tuple[str, ...]]] = []
    failed = set(getattr(scan.audit, "failed_specialists", ()))
    for report in scan.agent_results:
        if report.agent in failed:
            continue
        side = report.side.value if report.eligible and report.side.value in {"LONG", "SHORT"} else "HOLD"
        confidence = float(report.score) if side != "HOLD" else 0.0
        reports.append((str(report.agent), side, confidence, tuple(report.reasons)))
    consensus = scan.consensus
    consensus_side = consensus.side.value if consensus.eligible and consensus.side.value in {"LONG", "SHORT"} else "HOLD"
    reports.append(("orchestrator", consensus_side,
                    float(consensus.score) if consensus_side != "HOLD" else 0.0,
                    tuple(consensus.reasons)))
    decision = scan.final_decision
    if decision is not None:
        final_side = decision.side if decision.status == "DECIDED" and decision.side in {"LONG", "SHORT"} else "HOLD"
        reports.append(("final_adjudicator", final_side,
                        float(decision.confidence) if final_side != "HOLD" else 0.0,
                        tuple(decision.reasoning)))

    ids: list[str] = []
    for agent, side, confidence, evidence in reports:
        if not isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError(f"invalid confidence from {agent}; scan not journaled")
        for horizon in normalized_horizons:
            ids.append(journal.record(
                symbol=scan.symbol, timeframe=scan.timeframe, horizon_bars=horizon,
                agent=agent, provider=provider, model=model, side=side,
                confidence=confidence, entry_close=float(scan.latest_price),
                context=context, summary=f"{agent} forecast from audited specialist scan",
                evidence=list(evidence)[:12], limitations=limitations,
                regime=regime, created_ts=int(created_ms // 1000),
                created_ts_ms=created_ms, source_candle_ts_ms=source_candle_ms,
            ))
    return ids
