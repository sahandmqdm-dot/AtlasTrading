# Atlas Research Risk Orchestrator

`atlas.research.risk_orchestrator.orchestrate_research_risk` combines report-level findings from the Strategy Fleet, Capital Protection, Correlation, and Stress diagnostics.


## Verdicts
- `RESEARCH_CLEAR`: required reports present, at least one fleet candidate ranked, capital protection NORMAL, and no warning flags.
- `CAUTION`: diagnostics missing/invalid or warnings present; does not mean safe.
- `REDUCE_RESEARCH_RISK`: Capital Protection recommends a reduction.
- `STOP_RESEARCH_ALLOCATION`: Capital Protection hard threshold reached.
- `INSUFFICIENT_DATA`: no ranked strategy evidence.

## Inputs
Fleet and Capital Protection reports are required. Correlation and Stress reports are optional, but omission prevents `RESEARCH_CLEAR`. Reports that explicitly set `execution_enabled=True` are rejected. Stress caution threshold and high-correlation threshold are configurable; these defaults are heuristics, not calibrated risk limits.


## Limitations
This is a report-level rule engine, not a risk model, optimizer, exchange kill switch, or execution gate. It cannot authorize or prevent live orders. All results are advisory, execution remains disabled, and missing evidence is handled conservatively.
