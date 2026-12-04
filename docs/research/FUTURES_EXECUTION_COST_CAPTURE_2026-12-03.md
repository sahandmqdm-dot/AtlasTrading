# Futures execution-cost capture — 2026-12-03

## Purpose

Capture forward-only top-of-book observations for USDT linear perpetual markets, preserving venue identity. The observations support future spread and execution-cost evaluation; they are not historical quotes and do not authorize order execution.

## Implementation

- Added `BybitMarketDataProvider.fetch_order_book_snapshot()` for public V5 linear order books. It validates symbol identity, exchange timestamp, positive finite prices/quantities, ordered sides, duplicate levels, and crossed/locked books.
- Extended `scripts/android/futures_quality_collector.py` to archive Bybit and Bitget futures top-of-book snapshots into the research SQLite database. Stored source identifiers are `bybit_linear` and `bitget_linear`, kept distinct from legacy `bitget` observations and Ramzinex `ramzinex_spot` data.
- Mark, derivatives metrics, OHLCV, and order-book fetches now fail independently. A failed ticker/mark request no longer suppresses a healthy order-book endpoint.
- `atlas.research.execution_data_quality` now accepts an explicit `expected_source`. Mixed venues remain ineligible; each venue must be audited separately.
- The collector writes only public market data. No credentials, private endpoints, or order placement are involved.

## Verified live checkpoint

- Bitget linear top-of-book persistence succeeded for BTCUSDT, ETHUSDT, and SOLUSDT.
- First live checkpoint after deployment contained 9 `bitget_linear` snapshots (3 markets across 3 cycles); the SQLite source counts at that checkpoint were 4,255 legacy `bitget`, 9 `bitget_linear`, and 7,081 `ramzinex_spot` snapshots.
- Bybit requests currently return HTTP 403 from the Android network. The collector records this as a source error and does not fabricate Bybit observations. Because order-book collection is now independent of ticker/mark collection, it will still save Bybit depth if the order-book endpoint becomes reachable even while another endpoint is unavailable.
- Forward collection has only just started. It is not yet eligible for OOS spread evaluation: the default evidence policy requires 168 hours, at least 80% expected observation density, bounded gaps, fresh heartbeat, and a single expected venue.

## Tests

- Bybit adapter + Bitget adapter + execution-data-quality + OHLCV store: 79 passed.
- Full repository suite after source-isolated query filtering: 1,199 passed in 230.56s. Compileall and git diff --check completed with exit code 0.

## Operational command

    ATLAS_RESEARCH_DB=runtime/state/research_90d_clean.sqlite3 python scripts/android/futures_quality_collector.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --interval-seconds 30

Keep a single collector instance. Do not mix `bybit_linear`, `bitget_linear`, legacy `bitget`, or `ramzinex_spot` into one execution-cost report.

## Source-isolated query audit

The SQLite order-book query now accepts a `source` filter, and the execution-data report applies that filter before measuring coverage. This is necessary because the research database contains legacy Bitget and Ramzinex Spot observations alongside the new linear futures observations; quality reports must not ingest those unrelated rows and then label the mixed set as one venue.

At the latest audit checkpoint, Bitget linear had 10–11 forward snapshots per symbol and was correctly `collecting` due to insufficient forward duration. Bybit linear had zero snapshots because its public API requests remain HTTP 403. The default 168-hour minimum has not been weakened.

Additional source-filter and report tests: 21 passed. The full suite includes these changes and passed 1,199 tests.


## 2026-12-04 forward coverage checkpoint

A direct source-filtered audit of the active database (research_90d_clean.sqlite3, source bitget_linear, 10-second target interval) found approximately 3.30–5.06 hours of forward top-of-book coverage across the five tracked symbols. Observation density ranged from 78.6% to 87.3%; the three major pairs below the 80% threshold remain ineligible, and all five are below the 168-hour minimum. Latest observations were fresh at the checkpoint, so the current blockers are duration and, for BTC/ETH/SOL, density—not stale heartbeats.

Realized Bitget funding history contained 275 settlements per symbol from 2026-09-03 through 2026-12-03 16:00 UTC, source-isolated. This does not substitute for spread coverage: the OOS cost gate still blocks all five markets until their own forward order-book windows satisfy the coverage policy.

The orderbook_quality CLI now defaults to the explicit Futures source ID bitget_linear (rather than the legacy bitget source) and accepts --source for deliberate venue/source audits. This avoids silently evaluating legacy or unrelated snapshots under a Futures label.
