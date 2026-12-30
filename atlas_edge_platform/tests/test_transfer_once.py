import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "deploy" / "transfer_once.py"
SPEC = importlib.util.spec_from_file_location("atlas_transfer_once", MODULE_PATH)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def test_approval_token_is_consumed_once(tmp_path, monkeypatch):
    state = tmp_path / "state"
    logs = tmp_path / "logs"
    state.mkdir()
    approval = state / "transfer_approval.json"
    audit = logs / "transfer_approval_audit.jsonl"
    now = datetime.now(UTC)
    approval.write_text(
        json.dumps(
            {
                "approved": True,
                "scope": "vps_to_windows",
                "approved_date_utc": now.date().isoformat(),
                "expires_at": (now + timedelta(minutes=20)).isoformat(),
                "approval_method": "explicit_user_confirmation_via_operator",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "APPROVAL", approval)
    monkeypatch.setattr(mod, "AUDIT", audit)

    result = mod.consume_approval()
    assert result["reason"] == "one_use_approval_consumed"
    assert not approval.exists()
    consumed = list(state.glob("transfer_approval.consumed.*.json"))
    assert len(consumed) == 1
    assert json.loads(consumed[0].read_text(encoding="utf-8"))["approved"] is True
    assert len(audit.read_text(encoding="utf-8").splitlines()) == 1

    with pytest.raises(mod.TransferError, match="no_one_use_approval"):
        mod.consume_approval()


def test_expired_approval_is_not_consumed(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    approval = state / "transfer_approval.json"
    now = datetime.now(UTC)
    approval.write_text(
        json.dumps(
            {
                "approved": True,
                "scope": "vps_to_windows",
                "approved_date_utc": now.date().isoformat(),
                "expires_at": (now - timedelta(minutes=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "APPROVAL", approval)
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "AUDIT", tmp_path / "logs" / "audit.jsonl")
    with pytest.raises(mod.TransferError, match="approval_invalid_or_expired"):
        mod.consume_approval()
    assert approval.exists()


def _create_scope_db(path):
    import sqlite3

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("""
      CREATE TABLE market_events (
        event_id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, market_type TEXT, kind TEXT,
        is_backfill INTEGER, observed_at TEXT, available_at TEXT, received_at TEXT,
        exchange_ts_ms INTEGER, snapshot_id TEXT, payload_json TEXT, source TEXT
      )
    """)
    return conn


def _insert_scope_event(
    conn, event_id, venue, symbol, market_type, kind, index, *, backfill=0, bad_order=False
):
    base = datetime(2026, 12, 21, tzinfo=UTC) + timedelta(seconds=index)
    observed = base - timedelta(milliseconds=300)
    available = base - timedelta(milliseconds=150)
    received = base
    if bad_order:
        available = observed - timedelta(milliseconds=1)
    conn.execute(
        """INSERT INTO market_events
           (event_id,venue,symbol,market_type,kind,is_backfill,observed_at,available_at,
            received_at,exchange_ts_ms,snapshot_id,payload_json,source)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            event_id,
            venue,
            symbol,
            market_type,
            kind,
            backfill,
            observed.isoformat(),
            available.isoformat(),
            received.isoformat(),
            1000 + index,
            f"snap-{event_id}" if kind == "ORDERBOOK" else None,
            json.dumps({"n": index}),
            f"{venue}.{kind.lower()}",
        ),
    )


def _populate_scope_db(conn, *, bad_oldest=False):
    for venue in mod.FUTURES_VENUES:
        for symbol in mod.SYMBOLS:
            wire_symbol = symbol.replace("USDT", "_USDT") if venue == "gate" else symbol
            for kind, count in (
                ("CANDLE", 80),
                ("ORDERBOOK", 50),
                ("TICKER", 30),
                ("TRADE_AGGREGATE", 200),
            ):
                for i in range(count):
                    _insert_scope_event(
                        conn,
                        f"{venue}-{symbol}-{kind}-{i}",
                        venue,
                        wire_symbol,
                        "PERPETUAL",
                        kind,
                        i,
                        bad_order=bad_oldest
                        and venue == "bitget"
                        and symbol == "BTCUSDT"
                        and kind == "CANDLE"
                        and i == 0,
                    )
    for symbol in mod.SYMBOLS:
        for kind, count in (("ORDERBOOK", 100), ("TRADE", 20), ("INSTRUMENT", 2)):
            for i in range(count):
                _insert_scope_event(
                    conn, f"nobitex-{symbol}-{kind}-{i}", "nobitex", symbol, "MARGIN", kind, i
                )
    _insert_scope_event(
        conn, "out-of-scope-doge", "bitget", "DOGEUSDT", "PERPETUAL", "CANDLE", 9999
    )
    _insert_scope_event(
        conn, "backfill-btc", "bitget", "BTCUSDT", "PERPETUAL", "CANDLE", 10000, backfill=1
    )
    conn.commit()


def test_select_rows_uses_stratified_history_quotas(tmp_path):
    from collections import Counter

    db = _create_scope_db(tmp_path / "events.sqlite3")
    _populate_scope_db(db)
    rows = mod.select_rows(db, datetime(2026, 12, 22, tzinfo=UTC).isoformat())
    counts = Counter((r["venue"], r["symbol"], r["kind"]) for r in rows)
    assert len(rows) == 7212
    for venue in mod.FUTURES_VENUES:
        for symbol in mod.SYMBOLS:
            wire = symbol.replace("USDT", "_USDT") if venue == "gate" else symbol
            assert counts[(venue, wire, "CANDLE")] == 80
            assert counts[(venue, wire, "ORDERBOOK")] == 50
            assert counts[(venue, wire, "TICKER")] == 30
            assert counts[(venue, wire, "TRADE_AGGREGATE")] == 200
    for symbol in mod.SYMBOLS:
        assert counts[("nobitex", symbol, "ORDERBOOK")] == 100
        assert counts[("nobitex", symbol, "TRADE")] == 20
        assert counts[("nobitex", symbol, "INSTRUMENT")] == 2
    assert not any(r["symbol"] == "DOGEUSDT" for r in rows)
    assert not any(r["event_id"] == "backfill-btc" for r in rows)
    db.close()


def test_select_rows_fails_closed_on_pit_timestamp_order_violation(tmp_path):
    db = _create_scope_db(tmp_path / "events.sqlite3")
    _populate_scope_db(db, bad_oldest=True)
    with pytest.raises(mod.TransferError, match="pit_timestamp_order_violation"):
        mod.select_rows(db, datetime(2026, 12, 22, tzinfo=UTC).isoformat())
    db.close()


def test_legacy_main_is_disabled_before_consuming_approval(tmp_path, monkeypatch):
    approval = tmp_path / "transfer_approval.json"
    approval.write_text(json.dumps({"approved": True}), encoding="utf-8")
    monkeypatch.setattr(mod, "APPROVAL", approval)
    with pytest.raises(mod.TransferError, match="legacy_transfer_once_disabled"):
        mod.main()
    assert approval.exists()
