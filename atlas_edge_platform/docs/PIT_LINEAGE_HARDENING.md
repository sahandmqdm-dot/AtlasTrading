# PIT Lineage Hardening — Nobitex Margin Edge

## Scope

This change hardens the source-side Nobitex Margin collector and the incremental PIT exporter. It does not change the active VPS process, its SQLite database, transfer spool, receiver service, or scheduled tasks.

The collector's six-symbol scope remains:

- BTCUSDT
- ETHUSDT
- ZECUSDT
- SOLUSDT
- XRPUSDT
- NEARUSDT

## Raw payload hash

raw_payload_hash is SHA-256 over a deterministic canonical JSON serialization of the original provider object, captured before the collector maps it into Atlas' normalized event payload.

The hash is not a hash of the normalized event body, and it is not claimed to be a byte-for-byte hash of the original HTTP/WebSocket frame. The current public clients decode JSON before the event builder receives the object. If a future adapter retains raw wire bytes, it can pass those bytes explicitly.

Nobitex Margin instrument metadata, orderbook, and trade events now supply the original provider object to MarketEvent.create.

## Clock authority evidence

ClockAuthority samples Chrony tracking and selected-source output on a daemon worker thread. Event creation never waits for subprocess I/O or blocks the collector event loop. While the first sample is pending, the emitted fallback evidence is explicitly untrusted, so those events remain monitoring-only for PIT. A short cache avoids launching Chrony subprocesses for every market event. Each verified sample produces a compact canonical evidence object, including digests of the Chrony command outputs, and a content-addressed SHA-256 evidence ID. Full command output is not duplicated into every market event.

PIT eligibility requires all of the following:

- Evidence schema is atlas.clock-authority.evidence.v1.
- Evidence ID matches the canonical evidence object's SHA-256.
- Chrony is the trusted source, leap status is Normal, stratum is valid, and a selected source is present.
- Evidence capture is not stale relative to event receipt.
- Event metadata carries the same evidence ID and trusted flag.

When Chrony evidence is unavailable or untrusted, events may remain available for monitoring, but they are not PIT eligible.

## Storage and migration

The market_events table receives two additive nullable columns:

- raw_payload_hash
- clock_authority_evidence_id

The migration adds missing columns without rewriting legacy rows. Legacy events remain readable but are not retroactively certified. No hashes or clock evidence are fabricated for historical rows.

## Quality semantics

Market-quality rejection and PIT-lineage rejection are separate:

- Invalid timestamps, stale data, invalid payloads, and prohibited backfills remain rejected.
- Events that pass monitoring quality but lack PIT lineage may still be stored.
- Such events return accepted=true and pit_eligible=false, with explicit pit_reasons and persisted BLOCKER quality issues.

This preserves operational observability without allowing incomplete lineage into PIT.

## Exporter behavior

The incremental exporter now requires both lineage columns and validates each selected row's raw payload hash and clock evidence ID before snapshot creation. The manifest reports observed valid row counts; it no longer hardcodes raw_payload_hash_rows=0.

Any missing or invalid lineage aborts the export. Existing old rows are not repaired or backfilled into PIT.

## Safety and rollout boundary

- DRY_RUN / paper-only / no live execution remains unchanged.
- No production database was migrated by this source-only change.
- No active Collector was restarted or modified.
- No Market Data was transferred.
- Deployment and PIT certification remain separate approval gates.
