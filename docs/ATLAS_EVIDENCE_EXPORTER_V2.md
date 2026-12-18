# Atlas Evidence Export V2

## Purpose
The atlas.evidence.v2 document is the versioned source-evidence payload embedded in the outer read-only API envelope atlas.evidence-export.v1. The outer API envelope is unchanged.

## V2 change
Every evidence row must contain an origin field. Supported values:
- LIVE_RESPONSE: observed directly in a live provider response by the collecting adapter.
- BACKFILL: historical/backfilled data; not eligible for live-response cross-engine corroboration.
- UNKNOWN: origin cannot be proven; not eligible for live-response cross-engine corroboration.

The origin value participates in canonical JSON and the content hash. Changing origin changes the document hash.

## Required evidence fields
Evidence rows contain evidence_id, key, source, observed_at, available_at, received_at, timestamp_precision, source_event_id, raw_payload_hash, and origin.

## Consumer behavior
Atlas, APEX, and ChartAnalyzer validate V2 explicitly. Adapters preserve source row identity in source_row_key, copy the origin, and mark the row as provenance-verified only after source manifest hash and clock validation succeeds. The APEX cross-engine boundary only accepts LIVE_RESPONSE for live evidence; BACKFILL and UNKNOWN remain auditable but are rejected for live cross-engine validation.

## Compatibility
V1 is not reinterpreted or mutated. V2 is a new contract and uses a distinct schema identifier and hash. Producers and consumers must be upgraded together; unsupported V1 payloads fail closed until explicitly migrated/re-exported.
