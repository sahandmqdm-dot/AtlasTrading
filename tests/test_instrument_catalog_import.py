from __future__ import annotations

import hashlib
import json
import sqlite3

from atlas.market_data.database import AtlasMarketDataDatabase
from atlas.market_data.edge_import import import_instrument_catalog_batch


def make_catalog(path):
    db = sqlite3.connect(path)
    db.execute("""
        CREATE TABLE instruments(
            exchange TEXT NOT NULL,
            symbol TEXT NOT NULL,
            base TEXT,
            quote TEXT,
            settle TEXT,
            contract_type TEXT,
            status TEXT,
            raw_json TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            active INTEGER NOT NULL,
            PRIMARY KEY(exchange, symbol)
        )
    """)
    db.execute("""
        CREATE TABLE fetch_runs(
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            exchange TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            ok INTEGER NOT NULL,
            instrument_count INTEGER NOT NULL DEFAULT 0,
            error TEXT
        )
    """)
    stamp = "2026-12-21T00:00:00+00:00"
    rows = [
        ("gate", "BTC_USDT", "BTC", "USDT", "USDT", "USDT-PERPETUAL", "trading"),
        ("bitget", "BTCUSDT", "BTC", "USDT", "USDT", "USDT-PERPETUAL", "normal"),
        ("mexc", "BTC_USDT", "BTC", "USDT", "USDT", "USDT-PERPETUAL", 0),
        ("kucoin", "XBTUSDTM", "XBT", "USDT", "USDT", "USDT-PERPETUAL", "Open"),
        ("bybit", "BTCUSDT", "BTC", "USDT", "USDT", "LinearPerpetual", "Trading"),
    ]
    counts = {}
    for venue, symbol, base, quote, settle, contract_type, status in rows:
        raw = {"symbol": symbol, "status": status, "quote": quote, "settle": settle}
        db.execute(
            """INSERT INTO instruments(
                exchange,symbol,base,quote,settle,contract_type,status,
                raw_json,last_seen,active
            ) VALUES(?,?,?,?,?,?,?,?,?,1)""",
            (
                venue,
                symbol,
                base,
                quote,
                settle,
                contract_type,
                str(status),
                json.dumps(raw, sort_keys=True),
                stamp,
            ),
        )
        counts[venue] = counts.get(venue, 0) + 1
    for venue, count in counts.items():
        db.execute(
            """INSERT INTO fetch_runs(
                exchange,started_at,finished_at,ok,instrument_count,error
            ) VALUES(?,?,?,1,?,NULL)""",
            (venue, stamp, stamp, count),
        )
    db.commit()
    db.close()


def file_identity(path):
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size


def test_catalog_import_maps_native_exchange_statuses_and_replays(tmp_path):
    source = tmp_path / "catalog.sqlite3"
    make_catalog(source)
    digest, byte_count = file_identity(source)
    store = AtlasMarketDataDatabase(tmp_path / "atlas.sqlite3")

    first = import_instrument_catalog_batch(
        source,
        batch_id="catalog-batch-0001",
        source_node="vps-edge",
        expected_sha256=digest,
        expected_byte_count=byte_count,
        store=store,
    )
    second = import_instrument_catalog_batch(
        source,
        batch_id="catalog-batch-0001",
        source_node="vps-edge",
        expected_sha256=digest,
        expected_byte_count=byte_count,
        store=store,
    )

    assert first["status"] == "IMPORTED"
    assert first["imported_instrument_count"] == 5
    assert first["venue_counts"] == {"gate": 1, "bitget": 1, "mexc": 1, "kucoin": 1, "bybit": 1}
    assert second["status"] == "IMPORTED"
    assert second["readback_hash"] == first["readback_hash"]
    assert second["venue_counts"] == first["venue_counts"]

    with store.connect() as db:
        rows = db.execute(
            "SELECT venue,market_type,status FROM instrument_catalog ORDER BY venue"
        ).fetchall()
        assert [(r["venue"], r["market_type"], r["status"]) for r in rows] == [
            ("bitget", "PERPETUAL", "TRADING"),
            ("bybit", "PERPETUAL", "TRADING"),
            ("gate", "PERPETUAL", "TRADING"),
            ("kucoin", "PERPETUAL", "TRADING"),
            ("mexc", "PERPETUAL", "TRADING"),
        ]
        assert db.execute("SELECT COUNT(*) FROM catalog_transfer_receipts").fetchone()[0] == 1


def test_catalog_import_rejects_hash_mismatch_before_catalog_write(tmp_path):
    source = tmp_path / "catalog.sqlite3"
    make_catalog(source)
    store = AtlasMarketDataDatabase(tmp_path / "atlas.sqlite3")

    import pytest

    from atlas.market_data.edge_import import EdgeImportError

    with pytest.raises(EdgeImportError, match="sha256_mismatch"):
        import_instrument_catalog_batch(
            source,
            batch_id="catalog-batch-0002",
            source_node="vps-edge",
            expected_sha256="0" * 64,
            expected_byte_count=source.stat().st_size,
            store=store,
        )

    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM instrument_catalog").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM catalog_import_batches").fetchone()[0] == 0


def test_scoped_catalog_import_preserves_existing_unlisted_instruments(tmp_path):
    source = tmp_path / "catalog.sqlite3"
    make_catalog(source)
    digest, byte_count = file_identity(source)
    store = AtlasMarketDataDatabase(tmp_path / "atlas.sqlite3")
    with store.connect() as db:
        db.execute("""INSERT INTO instrument_catalog(
            venue,instrument_id,symbol,market_type,base_asset,quote_asset,settle_asset,
            status,raw_json,observed_at,received_at,source_batch_id
        ) VALUES('gate','ETH_USDT','ETH_USDT','PERPETUAL','ETH','USDT','USDT',
                 'TRADING','{}','2026-12-20T00:00:00+00:00',
                 '2026-12-20T00:00:00+00:00','older-batch')""")
    import_instrument_catalog_batch(
        source,
        batch_id="catalog-batch-0003",
        source_node="vps-edge",
        expected_sha256=digest,
        expected_byte_count=byte_count,
        store=store,
    )
    with store.connect() as db:
        row = db.execute(
            "SELECT status,source_batch_id FROM instrument_catalog WHERE venue='gate' AND instrument_id='ETH_USDT'"
        ).fetchone()
        assert tuple(row) == ("TRADING", "older-batch")
