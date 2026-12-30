"""Read-only adapter for the Nobitex Margin Intelligence dashboard.

This module never writes to Atlas databases and never submits orders. Candle
eligibility is derived from source lineage; backfill/unknown rows are excluded.
"""

from __future__ import annotations

import json
import sqlite3
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from atlas.analysis.margin_indicators import Bar
from atlas.analysis.margin_risk import load_config
from atlas.analysis.margin_scenario import CatalogInfo, MarketSnapshot, build_scenario

DEFAULT_SYMBOLS = ("BTCIRT", "ETHIRT", "ZECIRT", "SOLIRT", "XRPIRT", "NEARIRT")
MIN_PIT_BARS = 80


def _readonly(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=1.5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA busy_timeout=1200")
    return con


def load_margin_view(
    db_path: Path | str | None, symbol: str, *, now_s: int | None = None
) -> dict[str, Any]:
    """Load one Nobitex symbol and evaluate it using PIT-eligible rows only."""
    symbol = str(symbol).strip().upper()
    if db_path is None:
        return {"status": "UNAVAILABLE", "reason": "DB_PATH_NOT_CONFIGURED", "symbol": symbol}
    if symbol not in DEFAULT_SYMBOLS:
        return {"status": "UNAVAILABLE", "reason": "SYMBOL_NOT_ALLOWLISTED", "symbol": symbol}
    now_s = int(time.time()) if now_s is None else int(now_s)
    now_ms = now_s * 1000
    path = Path(db_path)
    try:
        con = _readonly(path)
    except (OSError, sqlite3.Error) as exc:
        return {
            "status": "UNAVAILABLE",
            "reason": f"DB_OPEN_FAILED:{type(exc).__name__}",
            "symbol": symbol,
        }

    try:
        rows = con.execute(
            """
            SELECT c.timestamp_s, c.open, c.high, c.low, c.close, c.volume,
                   c.received_at_ms, l.origin, l.first_observed_at_ms
            FROM candles c
            JOIN candle_source_lineage l
              ON l.venue_id=c.venue_id AND l.symbol=c.symbol
             AND l.resolution=c.resolution AND l.timestamp_s=c.timestamp_s
            WHERE c.venue_id='nobitex' AND c.symbol=? AND c.resolution='15'
              AND l.origin='LIVE_RESPONSE'
              AND l.first_observed_at_ms >= (c.timestamp_s + 900) * 1000
              AND c.received_at_ms >= l.first_observed_at_ms
            ORDER BY c.timestamp_s DESC LIMIT 240
            """,
            (symbol,),
        ).fetchall()
        rows = list(reversed(rows))
        bars = tuple(
            Bar(
                ts=int(r["timestamp_s"]),
                o=Decimal(r["open"]),
                h=Decimal(r["high"]),
                l=Decimal(r["low"]),
                c=Decimal(r["close"]),
                v=Decimal(r["volume"]),
            )
            for r in rows
        )

        book_row = con.execute(
            """
            SELECT exchange_ts_ms, received_at_ms, payload_json
            FROM orderbook_snapshots
            WHERE venue_id='nobitex' AND symbol=?
            ORDER BY id DESC LIMIT 1
            """,
            (symbol,),
        ).fetchone()
        bids: tuple[Any, ...] = ()
        asks: tuple[Any, ...] = ()
        book_age_s = None
        if book_row:
            payload = json.loads(book_row["payload_json"])
            bids = tuple(payload.get("bids") or ())
            asks = tuple(payload.get("asks") or ())
            book_age_s = Decimal(now_ms - int(book_row["received_at_ms"])) / Decimal(1000)

        catalog_row = con.execute(
            """
            SELECT position_fee_rate, max_leverage, buy_enabled, sell_enabled,
                   received_at_ms, timestamp_basis
            FROM margin_market_catalog
            WHERE venue_id='nobitex' AND product_type='MARGIN' AND symbol=?
            ORDER BY received_at_ms DESC LIMIT 1
            """,
            (symbol,),
        ).fetchone()
        if catalog_row:
            catalog_age = Decimal(now_ms - int(catalog_row["received_at_ms"])) / Decimal(1000)
            catalog = CatalogInfo(
                max_leverage=Decimal(catalog_row["max_leverage"]),
                buy_enabled=bool(catalog_row["buy_enabled"]),
                sell_enabled=bool(catalog_row["sell_enabled"]),
                age_s=int(catalog_age),
                timestamp_basis=str(catalog_row["timestamp_basis"]),
            )
            catalog_meta = {
                "age_s": int(catalog_age),
                "position_fee_rate": str(catalog_row["position_fee_rate"]),
                "fee_status": "UNVERIFIED_NOT_APPLIED",
                "timestamp_basis": catalog_row["timestamp_basis"],
            }
        else:
            catalog = CatalogInfo()
            catalog_meta = {"age_s": None, "fee_status": "UNAVAILABLE"}

    except (sqlite3.Error, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return {
            "status": "UNAVAILABLE",
            "reason": f"MARKET_DATA_READ_FAILED:{type(exc).__name__}",
            "symbol": symbol,
        }
    finally:
        con.close()

    lineage_verified = len(bars) >= MIN_PIT_BARS
    cfg, config_warnings = load_config()
    snap = MarketSnapshot(
        symbol=symbol,
        now_s=now_s,
        bars_15m=bars,
        lineage_verified=lineage_verified,
        bids=bids,
        asks=asks,
        book_age_s=book_age_s,
        catalog=catalog,
    )
    scenario = build_scenario(cfg, snap)
    latest_bar_age_s = None
    if bars:
        latest_bar_age_s = now_s - (bars[-1].ts + 900)
    return {
        "status": scenario.direction,
        "reason": scenario.reason,
        "symbol": symbol,
        "scenario": scenario.to_dict(),
        "bars_15m_pit": len(bars),
        "latest_bar_age_s": latest_bar_age_s,
        "book_age_s": str(book_age_s) if book_age_s is not None else None,
        "catalog": catalog_meta,
        "config_warnings": list(config_warnings),
        "risk_status": (scenario.risk_plan or {}).get("status", "UNAVAILABLE"),
        "paper_capital_irr": str(cfg.paper_capital_irr),
        "risk_pct": str(cfg.risk_pct),
        "risk_budget_irr": str(cfg.risk_budget_irr),
        "fee_rate_per_side": str(cfg.fee_rate_per_side)
        if cfg.fee_rate_per_side is not None
        else "UNAVAILABLE",
        "position_sizing": "UNAVAILABLE"
        if cfg.fee_rate_per_side is None
        else "CHECK_SCENARIO_GATES",
        "risk_authorized": False,
        "action_permitted": False,
        "monitoring_only": True,
        "live_trading_enabled": False,
    }
