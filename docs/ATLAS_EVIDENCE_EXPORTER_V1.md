# Atlas Evidence Exporter v1

## Status

Implemented as a read-only, fail-closed serialization boundary in
`atlas.integrations.evidence_exporter`. This is not yet a production-connected
exchange event exporter: current Atlas market-data models do not retain
source-native event IDs or per-field receive/availability timestamps.

## Contract

- Schema: `atlas.evidence.v1`.
- Snapshot identity: SHA-256 over canonical JSON containing scope, payload and
  provenance. Engine identity/version are deliberately outside this hash.
- Engine metadata: `engine_id` and `engine_version` describe the analysis
  implementation, not the market-data snapshot.
- Every payload field requires exactly one provenance record with a unique
  non-empty evidence ID, source, observed time, available time, local receive
  time and declared source timestamp precision (`s`, `ms`, `us`, or `ns`).
- All timestamps must be timezone-aware; available time cannot precede observed
  time; receive time cannot precede availability; none may exceed the caller's
  point-in-time cutoff.
- Decimal market values are serialized as fixed-point strings to avoid binary
  floating-point representation drift.
- No network calls, order methods, execution routes or live trading paths exist
  in this module.

## Current integration blocker

FuturesSnapshot now preserves a FieldProvenance record independently for
mark price, index price, funding rate and open interest. Each record retains
provider, deterministic response key, response timestamp classification,
local receive time, timestamp precision and raw parsed-payload hash. The two
ticker fields from one response intentionally share response lineage; this is
not misrepresented as four independent exchange events.

Bybit currently supplies a response-level time, not independent update
timestamps for each ticker field. Accordingly, the assembler preserves the
response-generation timestamp as provider-side available_at, leaves the
field-specific observed_at=None, and marks these records PIT-ineligible.
The exporter now requires all four per-field records, verifies provider,
source-event key, raw hash and all three clocks against the caller's evidence
records, and rejects any field that is not PIT-eligible. It therefore refuses
real Bybit ticker exports until a trustworthy availability timestamp is
available; callers cannot silently replace the missing clock with an invented
one. Risk-tier metadata separately preserves local risk_tiers_received_at;
its provider risk_tiers_observed_at intentionally remains null.

## Required next implementation

1. Obtain trustworthy field-specific observation timestamps for Mark Price,
   Index Price, Funding Rate and Open Interest. If the selected provider does
   not expose them, retain null and keep strict PIT export disabled for those
   fields; do not substitute response time or local receive time.
2. Keep Risk Tier metadata PIT-ineligible until a trustworthy provider
   observation timestamp and source identity are available.
3. Wire analyze_apex_snapshot into Atlas's application/orchestration service
   so the normal runtime consumes the APEX-authoritative InputSnapshot rather
   than independently assembling another provider snapshot.
4. Start the two local API services with their bearer tokens and run the APEX
   fan-out over real loopback TCP. The in-process ASGI smoke has passed, but
   service startup, TCP connectivity and environment wiring remain unverified.
5. Refine specialist-level evidence attribution. The current aggregate Atlas
   EngineSubmission binds the final adjudication to the exact candle and
   funding source rows, but does not yet identify which source rows each of the
   15 specialists independently consumed.

A SHA-256 digest proves integrity of the canonicalized bytes after capture; it
does not independently prove exchange origin, completeness or authenticity.
The provider ingestion boundary remains responsible for those claims.

## Validation

- `tests/test_evidence_exporter.py`: deterministic hash, required provenance,
  duplicate IDs, observed/available/received ordering, and point-in-time cutoffs.
- `tests/test_bybit_snapshot_assembler.py` and `tests/test_futures_snapshot.py`:
  receipt-vs-observation semantics, operational freshness, and PIT ineligibility.
- The exporter is read-only and does not authorize orders.


## Provider ingestion progress (Bybit OHLCV)

The provider-neutral `OHLCV` model now has optional fields for
`source_event_id`, `received_at`, `timestamp_precision` and
`raw_payload_hash`. Bybit OHLCV ingestion populates these from the native
kline row and response:
- `source_event_id` is a deterministic source-row key composed from Bybit
  category, symbol, interval and the exchange-provided candle start timestamp.
  It is a row identity derived from native fields, not a fabricated random ID.
- `received_at` is captured immediately after the HTTP JSON response has been
  decoded by the adapter. It is a local receive/availability approximation at
  application boundary, not a socket-level timestamp.
- `timestamp_precision=ms` reflects the Bybit kline timestamp input.
- `raw_payload_hash` is SHA-256 of canonicalized parsed JSON response content.

Two provider tests cover identity/metadata population and deterministic raw
payload hashing. This closes the OHLCV provenance gap for this Bybit adapter
only. Mark/index/funding/open-interest now preserve response-level lineage
inside FuturesSnapshot.field_provenance, but their individual update times are
not supplied by the Bybit ticker endpoint. Risk-tier configuration remains
without an authoritative observation timestamp.

## Provider ingestion progress (Bybit linear ticker response)

The linear ticker adapter now returns additive response-level provenance for
both fetch_mark_price and fetch_current_derivatives_metrics:
- source_event_id is a deterministic response key derived from Bybit's
  response time, requested symbol and endpoint. It is not an exchange-issued
  event ID and does not identify an individual field update.
- observed_at is the exchange response timestamp (time), explicitly marked
  as source_timestamp_kind=response_time; it must not be interpreted as the
  independent update time of each ticker field.
- received_at is captured after the HTTP JSON decode boundary.
- raw_payload_hash is SHA-256 over canonicalized parsed JSON.
- timestamp_precision=ms is emitted only when the exchange response timestamp
  is present and valid. Missing/invalid timestamps do not get fabricated.

The mark-price path also rejects a response whose symbol differs from the
requested instrument. Provider tests cover response metadata, timestamp
classification, deterministic source-key format and symbol mismatch rejection.

This is response-level lineage only; it is not a per-field update clock.
Funding settlement rows are handled separately by FundingObservation, which
keeps settlement time distinct from response time. Risk-tier configuration
still lacks an authoritative exchange observation timestamp and therefore
remains ineligible for strict PIT export. No exporter relaxation or
risk-calculation behavior change was made.


## Provider ingestion progress (Funding and risk-tier observations)

The Bybit linear adapter now exposes `fetch_funding_observations` without
removing the legacy `fetch_funding_rate_history` mapping API. Each funding
observation records:
- `observed_at`: the exchange-provided `fundingRateTimestamp` (settlement time);
- `response_observed_at`: the optional Bybit response-level `time`, kept separate;
- `received_at`: application receipt time after response decoding;
- a deterministic row key derived from symbol and settlement timestamp (not an
  exchange-issued event ID), millisecond precision, and the raw response hash.

Risk tiers now have a `fetch_risk_tier_snapshot` envelope while the legacy
`fetch_risk_tiers` tuple API remains available. The envelope records local
receipt time, endpoint, symbol and raw payload hash. `observed_at` and
`source_event_id` intentionally remain null because the risk-limit response
currently provides no authoritative observation timestamp or event identity.
This envelope is not eligible for strict point-in-time replay until that
missing exchange-side temporal provenance is supplied by a trustworthy source.

Tests cover settlement-vs-response timestamp separation, deterministic raw
payload hashing, and the deliberate absence of risk-tier observed time. No
risk formula, leverage policy, execution path, or live-order capability changed.


## Snapshot assembly correction (2026-12-08)

BybitSnapshotAssembler now consumes the typed fetch_risk_tier_snapshot
response when available. It copies the provider observed_at as-is (currently
None) and copies local received_at into a separate field. The legacy
fetch_risk_tiers tuple fallback is also marked with observation time None;
its local receipt time is recorded separately. No local clock value is assigned
to risk_tiers_observed_at.

For current operational use, the snapshot gate requires a fresh, timezone-aware
risk_tiers_received_at. Risk-tier values can therefore be inspected as
recently fetched configuration, while risk_tiers_pit_eligible remains false
until a trustworthy provider observation time exists. The evidence exporter
refuses to export risk tiers into a strict PIT evidence set while that time is
missing.

The exporter provenance envelope now requires received_at independently
from observed_at and available_at; all three are serialized into the
content-addressed manifest. This preserves three distinct clocks rather than
collapsing them into one.


## Per-field derivatives lineage (2026-12-08)

FuturesSnapshot.field_provenance now contains four explicit records:
mark_price, index_price, funding_rate and open_interest. The assembler
copies response-level metadata from the corresponding Bybit ticker response.
source_event_id remains a deterministic response key derived from provider
fields, not an exchange-issued event ID. The Bybit response time is classified
as provider-side available_at, not as an independent field observation time.
field-specific observed_at remains null. received_at remains the local
application receive timestamp.

FieldProvenance.pit_eligible requires provider, response key, observed,
available and received clocks, precision and raw payload hash. The exporter
requires exactly one provenance record for each of the four core fields and
cross-checks the caller-supplied evidence against the snapshot's source key,
provider, hash and clocks. The current Bybit ticker records intentionally fail
PIT eligibility until the missing availability clock is sourced from a
trustworthy provider boundary. This is a deliberate fail-closed result, not a
data ingestion failure for present-day operational analysis.

Focused validation after this change: 33 tests passed across the snapshot,
assembler and exporter suites; Ruff passed on all changed Python files.


## APEX shared-snapshot consumer (2026-12-08)

Atlas now has a read-only consumer at atlas.integrations.apex_snapshot.
consume_apex_snapshot accepts the serialized APEX InputSnapshot envelope,
recomputes the APEX identity hash and payload hash, reconstructs and verifies
the original Atlas source-manifest hash, and checks evidence/input identity,
provider, source-row keys, raw hashes, timestamp precision and PIT clocks.
It returns typed OHLCV rows, four FieldProvenance records and the derivatives
values without calling a provider or refreshing market data.

The consumer rejects Binance, unsupported domains/schemas, duplicate evidence,
missing source lineage, post-cutoff receive times and mismatched symbols or
timeframes. It has no order or execution methods.

A cross-project synthetic smoke test now verifies:
Atlas Export -> APEX InputSnapshot -> Atlas consumer + ChartAnalyzer consumer.
Both consumers independently reproduce the exact APEX snapshot_id and
payload hash. This proves contract interoperability with deterministic
fixtures only; it does not establish live exchange provenance or prove that
the API route now invokes the existing 15-specialist pipeline from the shared
object. The APEX fan-out client has passed an in-process ASGI smoke against both
actual API route implementations, but real loopback TCP startup/wiring and
per-specialist evidence references remain incomplete. Cross-engine voting remains disabled.


## Shared-snapshot analysis bridge verification (2026-12-08)

Atlas exposes analyze_apex_snapshot(envelope), which first calls the strict
read-only consume_apex_snapshot validator and then passes only the verified
snapshot candles and explicitly supplied funding/open-interest values into
the existing 15-specialist analyze_candles pipeline. It does not fetch data,
refresh a cache, or send orders. It fails closed when fewer than 30 candles
are supplied or the provider/contract is outside the current Bybit linear
scope. It does not fabricate open-interest deltas or per-field clocks.

A synthetic end-to-end run has now exercised:
1. Atlas FuturesSnapshot -> Atlas Evidence Exporter.
2. APEX Atlas adapter -> APEX-owned immutable InputSnapshot.
3. Atlas analyze_apex_snapshot -> all 15 existing specialists.
4. ChartAnalyzer verified-snapshot consumer -> descriptive snapshot analysis.

Both engines consumed the same serialized envelope and reproduced the same
snapshot identity and content hash. Atlas returned 15 specialist reports and
a passing data-quality result; ChartAnalyzer returned the same 30-candle scope
with trade_action=None. This remains a synthetic contract test, not proof of
production market-data lineage or production orchestration wiring.

Latest complete Atlas suite: 638 passed. Ruff passed on all changed integration,
snapshot and exporter files. No live execution path was added.


## Atlas shared API analysis route (2026-12-08)

The existing Starlette shared API now has a contract-tested
POST /api/v1/research/apex-snapshot/analyze route. It requires the configured
Bearer token when one is set, rejects request bodies over 12 MB, accepts only
the APEX immutable snapshot envelope, and delegates to analyze_apex_snapshot.
The response echoes snapshot_id and payload hash and includes the 15 specialist
reports, consensus, final adjudication and audit identifiers. It explicitly
returns execution_authorized=false and order_routes_available=false.

Route tests verify authentication failure, invalid-envelope rejection and a
successful 15-specialist response using a synthetic snapshot. The analysis
pipeline may append its decision/audit history; this is a research-state write,
not a read-only database operation. No order or wallet route is exposed.


Final suite-count correction: after adding authenticated API route coverage,
the latest full Atlas suite completed with 637 passed and Ruff passed on all
changed integration, snapshot, exporter and API test files. The earlier
intermediate 632-test count is superseded.
