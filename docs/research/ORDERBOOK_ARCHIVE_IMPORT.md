# Historical Order Book Archive Import

## Scope and safety

This pipeline stores normalized historical L2 snapshots separately from the forward Bitget collector. It does not reconstruct missing book updates, infer queue position, or claim exact fills. The archive's exchange timestamp and source provenance are retained. Historical archive eligibility and live-forward stability are separate validations.

## Normalized interchange format

The importer intentionally does not guess the exchange's evolving ZIP/CSV layout. Convert an exchange export to a CSV with exactly these required columns:

```csv
timestamp,symbol,side,price,quantity
1796200000000,BTCUSDT,bid,60000.0,1.25
1796200000000,BTCUSDT,bid,59999.5,2.00
1796200000000,BTCUSDT,ask,60000.5,1.10
1796200000000,BTCUSDT,ask,60001.0,3.00
```

- `timestamp`: Unix milliseconds or timezone-aware ISO-8601.
- `symbol`: crypto USDT perpetual symbol (e.g. `BTCUSDT`).
- `side`: `bid`/`ask` (also accepts `buy`/`sell` and `b`/`a`).
- `price`, `quantity`: finite positive numbers.
- Rows must be sorted by symbol then timestamp; all levels for a snapshot must be contiguous.
- ZIP input must contain exactly one CSV member. CSV and CSV.GZ are also supported.
- Bids must be strictly descending, asks strictly ascending, and best bid below best ask.

## Commands

Validation only (default; no persistent import):

```bash
python scripts/android/import_orderbook_archive.py /path/to/normalized_depth.zip --source bitget_archive
```

Persist after reviewing the validation result:

```bash
ATLAS_RESEARCH_DB=runtime/state/research_90d_clean.sqlite3 \
python scripts/android/import_orderbook_archive.py /path/to/normalized_depth.zip --source bitget_archive --apply
```

Use `okx_archive` for OKX exports. The importer writes full levels to `order_book_levels` and a derived top-of-book row to `order_book_snapshots` for compatibility with existing spread research. Re-imports are idempotent; conflicting snapshots fail closed.

## Validation policy

`order_book_levels` is the canonical L2 representation. `order_book_snapshots` is only a top-of-book projection. Do not mix archive samples with the live collector's continuity score. The live collector gate remains a forward-only operational check. Archive validation must separately report symbol/instrument coverage, time coverage, timestamp uniqueness, depth count, side ordering, precision, and source file provenance before an archive is used in execution-cost research.

## Exchange sources

- Bitget Futures Depth is available from the official [Data Download Center](https://www.bitget.com/data-download). Bitget describes it as bid/ask snapshots with price levels merged by precision; it is not a full event-level queue reconstruction.
- OKX advertises historical high-resolution L2 downloads on its [Historical Data](https://www.okx.com/historical-data) page. Instrument/date coverage and actual file schema must be checked for each export.

## Inspect a raw exchange export before conversion

Place the downloaded archive in `runtime/inbox/orderbook/`, then inspect its container and first few text records without extracting or importing it:

```bash
mkdir -p runtime/inbox/orderbook
python scripts/android/inspect_orderbook_archive.py runtime/inbox/orderbook/EXCHANGE_FILE.zip
```

The inspector is read-only and only samples a bounded number of lines. Use its output to write/verify the exchange-specific adapter; do not rename fields by assumption.
