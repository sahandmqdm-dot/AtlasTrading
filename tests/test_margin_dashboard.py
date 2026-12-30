import json
import sqlite3

from atlas.analysis.margin_dashboard import load_margin_view


def _db(path, *, now_s=2_000_000_000, catalog_age_s=3 * 86400, book_age_s=10):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE candles (
            venue_id TEXT, symbol TEXT, resolution TEXT, timestamp_s INTEGER,
            open TEXT, high TEXT, low TEXT, close TEXT, volume TEXT,
            received_at_ms INTEGER, processed_at_ms INTEGER
        );
        CREATE TABLE candle_source_lineage (
            venue_id TEXT, symbol TEXT, resolution TEXT, timestamp_s INTEGER,
            source_row_key TEXT, origin TEXT, first_observed_at_ms INTEGER,
            source_timestamp_ms INTEGER, payload_sha256 TEXT
        );
        CREATE TABLE orderbook_snapshots (
            id INTEGER PRIMARY KEY, venue_id TEXT, symbol TEXT, exchange_ts_ms INTEGER,
            received_at_ms INTEGER, best_bid TEXT, best_bid_qty TEXT, best_ask TEXT,
            best_ask_qty TEXT, last_trade_price TEXT, payload_json TEXT, processed_at_ms INTEGER
        );
        CREATE TABLE margin_market_catalog (
            snapshot_id TEXT, venue_id TEXT, product_type TEXT, symbol TEXT,
            position_fee_rate TEXT, max_leverage TEXT, buy_enabled INTEGER,
            sell_enabled INTEGER, received_at_ms INTEGER, timestamp_basis TEXT
        );
        """
    )
    start = now_s - 90 * 900
    for i in range(90):
        ts = start + i * 900
        px = 10000 + i * 10
        close_ms = (ts + 900) * 1000
        con.execute(
            "INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "nobitex",
                "BTCIRT",
                "15",
                ts,
                str(px),
                str(px + 20),
                str(px - 20),
                str(px + 10),
                "12",
                close_ms,
                close_ms,
            ),
        )
        con.execute(
            "INSERT INTO candle_source_lineage VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "nobitex",
                "BTCIRT",
                "15",
                ts,
                f"row-{i}",
                "LIVE_RESPONSE",
                close_ms,
                close_ms,
                f"{i:064x}",
            ),
        )
    received = (now_s - book_age_s) * 1000
    payload = json.dumps(
        {
            "bids": [["108900", "10"], ["108800", "20"]],
            "asks": [["109100", "10"], ["109200", "20"]],
        }
    )
    con.execute(
        "INSERT INTO orderbook_snapshots VALUES (1,'nobitex','BTCIRT',?,?,?,?,?,?,?,?,?)",
        (received, received, "108900", "10", "109100", "10", "109000", payload, received),
    )
    catalog_received = (now_s - catalog_age_s) * 1000
    con.execute(
        "INSERT INTO margin_market_catalog VALUES ('cat-1','nobitex','MARGIN','BTCIRT','0.0005','5',1,1,?,'CLIENT_RECEIPT_ONLY')",
        (catalog_received,),
    )
    con.commit()
    con.close()


def test_rejects_non_allowlisted_symbol_without_opening_database(tmp_path):
    result = load_margin_view(tmp_path / "missing.db", "DOGEIRT")
    assert result["reason"] == "SYMBOL_NOT_ALLOWLISTED"


def test_reads_only_pit_live_candles_and_marks_old_catalog(tmp_path):
    db = tmp_path / "market.db"
    now_s = 2_000_000_000
    _db(db, now_s=now_s, catalog_age_s=3 * 86400)
    result = load_margin_view(db, "BTCIRT", now_s=now_s)
    assert result["bars_15m_pit"] == 90
    assert result["catalog"]["age_s"] == 3 * 86400
    assert result["catalog"]["fee_status"] == "UNVERIFIED_NOT_APPLIED"
    assert result["position_sizing"] == "UNAVAILABLE"
    assert result["risk_authorized"] is False
    assert result["action_permitted"] is False
    assert result["live_trading_enabled"] is False
    assert result["status"] not in ("LONG", "SHORT")


def test_backfill_and_early_observation_are_excluded_from_pit(tmp_path):
    db = tmp_path / "market.db"
    now_s = 2_000_000_000
    _db(db, now_s=now_s, catalog_age_s=3 * 86400)
    con = sqlite3.connect(db)
    ts = now_s
    px = 20000
    con.execute(
        "INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "nobitex",
            "BTCIRT",
            "15",
            ts,
            str(px),
            str(px + 20),
            str(px - 20),
            str(px + 10),
            "12",
            now_s * 1000,
            now_s * 1000,
        ),
    )
    con.execute(
        "INSERT INTO candle_source_lineage VALUES (?,?,?,?,?,?,?,?,?)",
        (
            "nobitex",
            "BTCIRT",
            "15",
            ts,
            "backfill",
            "BACKFILL",
            now_s * 1000,
            now_s * 1000,
            "f" * 64,
        ),
    )
    con.commit()
    con.close()
    result = load_margin_view(db, "BTCIRT", now_s=now_s)
    assert result["bars_15m_pit"] == 90


def test_missing_market_schema_fails_closed(tmp_path):
    db = tmp_path / "empty.db"
    sqlite3.connect(db).close()
    result = load_margin_view(db, "BTCIRT", now_s=2_000_000_000)
    assert result["status"] == "UNAVAILABLE"
    assert result["reason"].startswith("MARKET_DATA_READ_FAILED:")

def test_unconfigured_database_path_fails_closed():
    result = load_margin_view(None, "BTCIRT")
    assert result["status"] == "UNAVAILABLE"
    assert result["reason"] == "DB_PATH_NOT_CONFIGURED"

def test_margin_universe_contains_six_nobitex_irt_pairs():
    from atlas.analysis.margin_dashboard import DEFAULT_SYMBOLS

    assert DEFAULT_SYMBOLS == ("BTCIRT", "ETHIRT", "ZECIRT", "SOLIRT", "XRPIRT", "NEARIRT")
