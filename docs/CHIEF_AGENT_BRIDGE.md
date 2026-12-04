# Chief Intelligence ↔ 15-Specialist Bridge

## Purpose

The bridge exposes deterministic, auditable attribution for each specialist report as it moves through weighted consensus and independent adjudication. It does not create another model vote and does not authorize execution.

## Per-agent fields

- `received`: a validated `AgentResult` exists for the specialist.
- `evidence_family`: the canonical family mapping shared with Chief feedback.
- `consensus_weight` / `weighted_influence`: the configured consensus weight and `score × weight` for eligible directional reports; zero for HOLD, ineligible, or vetoed reports.
- `consensus_role`: `SUPPORTS_CONSENSUS`, `OPPOSES_CONSENSUS`, `NO_DIRECTIONAL_VOTE`, `CONSENSUS_BLOCKED`, or `VETO`.
- `adjudicator_reviewed` / `adjudicator_role`: whether the independent adjudicator report includes the specialist and whether it aligns, conflicts, is neutral, or was reviewed without a final direction.
- `execution_authorization`: always `NONE`.

## Safety and interpretation

- The exact 15-agent roster remains mandatory; malformed or duplicate reports are rejected.
- The independent adjudicator remains separate from weighted consensus.
- Evidence-family counts expose correlated/overlapping roles; they are not a statistical independence estimate.
- `chief_feedback` remains the separate final Chief outcome classification. An aligned agent is not marked accepted unless Chief returns a paper candidate.
- Missing Futures Mark Price, stale risk tiers, data-quality failures, vetoes, or strategy disagreement continue to fail closed.
- Paper-only operation, `DRY_RUN=True`, no live order routes, and Kill Switch protections remain unchanged.

## Validation

The bridge is built inside `analyze_candles()` from the exact validated reports, consensus, and adjudicator output. The same trace is attached to `MarketScan`, included in the decision-history context, exposed through `/api/agent-engine`, and displayed in the Android dashboard specialist table and Streamlit neural inspector.
