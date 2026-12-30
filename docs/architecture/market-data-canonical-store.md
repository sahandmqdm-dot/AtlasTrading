# Atlas Canonical Market Data Store

## Authority and placement

The canonical Market Data database is:

`ATLAS_MARKET_DATA_DB` (default: `runtime/atlas_market_data.sqlite3` under the Atlas repository)

Windows Atlas is the system of record. VPS and Android are bounded edge collectors with temporary durable spools; neither is an authoritative analytics database. APEX-Quant and ChartAnalyzer must consume Atlas contracts rather than maintain competing market-data stores.

## Storage domains

- `candles`, `candle_evidence`, `raw_payload_archive`: validated OHLCV and source lineage, implemented by `OHLCVDatasetStore`.
- `market_events`: append-only generic event stream for ticker, trades, order-book snapshots/deltas, funding, open interest, liquidations, mark/index prices and other typed market observations.
- `instrument_catalog`: venue-native instrument identity and verified market classification. SPOT, MARGIN, PERPETUAL and UNKNOWN are distinct; margin must never be relabelled as perpetual.
- `ingestion_batches`, `transfer_receipts`: batch identity, source, SHA-256, byte count, event count, import state and read-back receipt.
- `market_data_meta`, `schema_migrations`: schema version and migration history.

## Durability

- SQLite WAL journal mode.
- FULL synchronous durability on write connections.
- Foreign keys and a 30-second busy timeout.
- Append-only event identity; duplicate event IDs are idempotent only when immutable content matches.
- Conflicting duplicate IDs fail closed.
- Batch import is one IMMEDIATE transaction. A receipt is committed only with the imported batch status.
- Read-back count and deterministic content hash are calculated before returning IMPORTED.
- Replayed imported batches return their stored receipt.

## Point-in-time evidence

Keep `exchange_ts_ms`, `received_at`, `available_at`, and `observed_at` separate. Missing availability or receipt evidence must not be synthesized. Backfill is explicitly marked and cannot be certified as live PIT. The database preserves evidence; the PIT quality gate decides eligibility.

## Operational boundaries

- Database bootstrap creates schema only; it does not start a collector or contact an exchange.
- The collection service and `scripts/collect_ohlcv.py` defaults now point to this canonical database. Explicit test/isolated paths remain supported.
- Collector state/checkpoints remain separate from market observations.
- No live trading, private account API, order route, or credential is introduced.
- The legacy VPS inventory batches remain STAGED_NOT_IMPORTED. They are instrument-discovery data, not market time-series, and require a separately reviewed mapping/import procedure.
- Receiver v2 implementation is staged in `scripts/vps_receiver_v2.py`. It accepts only the configured VPS peer and `/v2/events`, validates the upload hash and byte count, then invokes the streaming SQLite importer. It has not been started or network-soak tested; the current listener remains v1 staging-only.
- The importer performs schema validation, transactional import, read-back count/content hash and durable receipt verification before returning the exact `IMPORTED` acknowledgement expected by the VPS spool purger.

## Qualification blockers

The database bootstrap and local event-store tests do not certify the end-to-end VPS pipeline. Before the 168-hour PIT qualification starts, complete receiver v2, edge event adapters, durable checkpoints, clock-authority integration, reconnect/backpressure/fault-injection tests and a full soak. Keep trading disabled and PAPER_ONLY.


## VPS transfer qualification update — 2026-12-20

- The VPS transfer client now creates a consistent SQLite snapshot using SQLite's backup API, hashes the finalized file, records its event count and computes an expected deterministic read-back hash from canonical event payloads.
- The receiver ACK is accepted only when batch ID, SHA-256, byte count, imported event count, status, timezone-aware acknowledgement timestamp and the exact expected read-back hash match.
- Before spool deletion, the receiver receipt is durably written. Interrupted cleanup is recoverable from that receipt. Completed receipts are retained under the spool's `completed/` directory. The source Edge database is never deleted by this path.
- VPS-to-Windows end-to-end test passed using a synthetic one-event Edge database and an isolated temporary Windows receiver on port 8790. The Windows test database reported `integrity_check=ok`, one imported event and one `IMPORTED` receipt. VPS reported `source_database_preserved=true`, `pending_snapshot_removed_after_imported_ack=true`, and a completed receipt.
- A read-back separator mismatch was found during the first integration run. It caused the VPS client to reject the ACK and preserve its spool. The receiver hash implementation was corrected to use explicit NUL/newline bytes; the subsequent end-to-end run passed with matching hash `8920baa624e349fe0a935c144cb4fdab86b4970ae76c0af6300cbfbffababf9e`.
- Windows canonical DB remained untouched by the integration test: `integrity_check=ok`, zero market events and zero transfer batches.
- Windows focused suite: **38 passed**; VPS suite: **20 passed**; compileall and `git diff --check`: PASS.
- Temporary receiver process, temporary firewall rule and test port 8790 were removed. Existing production Receiver v1 remains healthy in staging-only mode on port 8789.
- No VPS collector process or Atlas collector systemd unit was activated. The 168-hour PIT qualification has not started.
