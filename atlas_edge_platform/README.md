# Atlas Edge — Nobitex Margin Collector

This source slice contains the Atlas Edge runtime modules, tests, and incremental transfer exporter required to operate and audit the Nobitex Margin collector.

## Scope and safety

- Primary venue: Nobitex public Margin market data.
- Agreed symbols: BTCUSDT, ETHUSDT, ZECUSDT, SOLUSDT, XRPUSDT, NEARUSDT.
- Public market-data endpoints only; no private account credentials.
- No order submission, no live execution, no Binance integration.
- External futures feeds remain confirmation data and do not replace Nobitex Margin as the primary market.

## PIT lineage

The collector stores both:

- raw_payload_hash: SHA-256 of canonical JSON for the original provider object before normalization.
- clock_authority_evidence_id: SHA-256 content ID for the associated Chrony evidence object.

Clock sampling runs asynchronously in a daemon thread. Event creation does not block on Chrony subprocesses. Until a trusted sample is available, events are retained for monitoring but are not PIT eligible.

Legacy rows are not retroactively hashed or certified. The additive SQLite migration leaves their lineage columns NULL, and the incremental exporter rejects missing or invalid lineage.

See docs/PIT_LINEAGE_HARDENING.md for the full contract and rollout boundary.

## Validation

From this directory:

```powershell
python -m compileall -q atlas_edge tests deploy
python -m pytest -q
python -m ruff check atlas_edge/clock.py atlas_edge/domain.py atlas_edge/quality.py atlas_edge/storage.py atlas_edge/service.py atlas_edge/nobitex_margin_collector.py deploy/export_nobitex_margin6_incremental.py
```

Runtime state, databases, logs, spool files, and virtual environments are intentionally excluded from version control.

## Transfer safety boundary

- The legacy `TransferManager` uploader, `TransferWorker` CLI, and `deploy/transfer_once.py` are disabled. They previously deleted acknowledged rows from the VPS source database.
- Do not use legacy transfer entrypoints or install an `atlas-edge-transfer` service.
- The supported Nobitex Margin path is `deploy/export_nobitex_margin6_incremental.py`: it opens the source database read-only, tracks exact acknowledged event IDs in a separate sidecar ledger, and retains source rows.
- ACK validation, readback hash, byte count, event count, and watermark advancement remain independent gates.
