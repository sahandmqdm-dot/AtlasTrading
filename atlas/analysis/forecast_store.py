"""Transactional SQLite persistence for the forecast ledger.

Only research forecasts and price-only outcomes are stored here. Credentials,
exchange clients, API responses, and execution orders are deliberately excluded.
"""
from __future__ import annotations

import sqlite3
from math import isfinite
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterator

from atlas.analysis.forecast_ledger import (
    ForecastDirection,
    ForecastOutcome,
    ForecastRecord,
    OutcomeLabel,
)


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(UTC).isoformat()


class ForecastStore:
    """Small SQLite repository with idempotent writes and strict foreign keys."""

    def __init__(self, database_path: str | Path, *, timeout_seconds: float = 5.0) -> None:
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a finite positive number")
        self.database_path = str(database_path)
        self.timeout_seconds = timeout_seconds
        if self.database_path == ":memory:":
            raise ValueError("use a file-backed SQLite database for persistent connections")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.database_path, timeout=self.timeout_seconds, isolation_level=None
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(f"PRAGMA busy_timeout = {int(self.timeout_seconds * 1000)}")
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS forecasts (
                    prediction_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    source TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    direction TEXT NOT NULL CHECK(direction IN ('LONG', 'SHORT')),
                    strength REAL NOT NULL CHECK(strength >= 0 AND strength <= 1),
                    regime TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    horizon_bars INTEGER NOT NULL CHECK(horizon_bars > 0),
                    reference_price TEXT NOT NULL,
                    strategy_version TEXT NOT NULL,
                    reference_candle_at TEXT
                );
                CREATE TABLE IF NOT EXISTS outcomes (
                    prediction_id TEXT PRIMARY KEY REFERENCES forecasts(prediction_id),
                    evaluated_at TEXT NOT NULL,
                    exit_price TEXT NOT NULL,
                    market_return_pct TEXT NOT NULL,
                    directional_return_pct TEXT NOT NULL,
                    label TEXT NOT NULL CHECK(label IN ('WIN', 'LOSS', 'NEUTRAL'))
                );
                CREATE INDEX IF NOT EXISTS idx_forecasts_scope
                    ON forecasts(agent, symbol, source, regime, timeframe, created_at);
                CREATE INDEX IF NOT EXISTS idx_outcomes_evaluated
                    ON outcomes(evaluated_at);
                """
            )
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(forecasts)")}
            if "reference_candle_at" not in columns:
                connection.execute("ALTER TABLE forecasts ADD COLUMN reference_candle_at TEXT")

    @staticmethod
    def _forecast_values(item: ForecastRecord) -> tuple[object, ...]:
        return (
            item.prediction_id, item.symbol, item.timeframe, item.source, item.agent,
            item.direction.value, float(item.strength), item.regime,
            _utc_iso(item.created_at), item.horizon_bars, str(item.reference_price),
            item.strategy_version,
            _utc_iso(item.reference_candle_at) if item.reference_candle_at else None,
        )

    def save_forecast(self, forecast: ForecastRecord) -> bool:
        """Insert once; return False for an identical replay, reject ID collisions."""
        values = self._forecast_values(forecast)
        columns = (
            "prediction_id", "symbol", "timeframe", "source", "agent", "direction",
            "strength", "regime", "created_at", "horizon_bars", "reference_price",
            "strategy_version", "reference_candle_at",
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM forecasts WHERE prediction_id = ?", (forecast.prediction_id,)
            ).fetchone()
            if row is not None:
                existing = tuple(row[column] for column in columns)
                connection.rollback()
                if existing == values:
                    return False
                raise ValueError("prediction_id already exists with different forecast data")
            placeholders = ",".join("?" for _ in values)
            connection.execute(
                f"INSERT INTO forecasts ({','.join(columns)}) VALUES ({placeholders})", values
            )
            connection.commit()
        return True

    def save_outcome(self, outcome: ForecastOutcome) -> bool:
        """Insert an outcome once; exact retries are idempotent, mutations are rejected."""
        values = (
            outcome.prediction_id, _utc_iso(outcome.evaluated_at), str(outcome.exit_price),
            str(outcome.market_return_pct), str(outcome.directional_return_pct),
            outcome.label.value,
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM outcomes WHERE prediction_id = ?", (outcome.prediction_id,)
            ).fetchone()
            if row is not None:
                existing = tuple(row[key] for key in (
                    "prediction_id", "evaluated_at", "exit_price", "market_return_pct",
                    "directional_return_pct", "label",
                ))
                connection.rollback()
                if existing == values:
                    return False
                raise ValueError("outcome already exists with different evaluation data")
            forecast_row = connection.execute(
                "SELECT created_at FROM forecasts WHERE prediction_id = ?",
                (outcome.prediction_id,),
            ).fetchone()
            if forecast_row is None:
                connection.rollback()
                raise ValueError("cannot store outcome without its forecast")
            created_at = datetime.fromisoformat(forecast_row["created_at"])
            if outcome.evaluated_at <= created_at:
                connection.rollback()
                raise ValueError("outcome must be evaluated after forecast creation")
            connection.execute(
                """INSERT INTO outcomes
                (prediction_id, evaluated_at, exit_price, market_return_pct,
                 directional_return_pct, label) VALUES (?, ?, ?, ?, ?, ?)""",
                values,
            )
            connection.commit()
        return True

    def load_records(
        self, *, as_of: datetime | None = None
    ) -> tuple[tuple[ForecastRecord, ...], tuple[ForecastOutcome, ...]]:
        """Load records; when as_of is set, exclude outcomes not yet observable then."""
        if as_of is not None and (as_of.tzinfo is None or as_of.utcoffset() is None):
            raise ValueError("as_of must be timezone-aware")
        with self._connect() as connection:
            forecast_rows = connection.execute(
                "SELECT * FROM forecasts ORDER BY created_at, prediction_id"
            ).fetchall()
            query = "SELECT * FROM outcomes"
            parameters: tuple[str, ...] = ()
            if as_of is not None:
                query += " WHERE evaluated_at <= ?"
                parameters = (_utc_iso(as_of),)
            outcome_rows = connection.execute(
                query + " ORDER BY evaluated_at, prediction_id", parameters
            ).fetchall()

        forecasts = tuple(
            ForecastRecord(
                prediction_id=row["prediction_id"], symbol=row["symbol"],
                timeframe=row["timeframe"], source=row["source"], agent=row["agent"],
                direction=ForecastDirection(row["direction"]), strength=row["strength"],
                regime=row["regime"], created_at=datetime.fromisoformat(row["created_at"]),
                horizon_bars=row["horizon_bars"],
                reference_price=Decimal(row["reference_price"]),
                strategy_version=row["strategy_version"],
                reference_candle_at=(
                    datetime.fromisoformat(row["reference_candle_at"])
                    if row["reference_candle_at"] else None
                ),
            )
            for row in forecast_rows
        )
        outcomes = tuple(
            ForecastOutcome(
                prediction_id=row["prediction_id"],
                evaluated_at=datetime.fromisoformat(row["evaluated_at"]),
                exit_price=Decimal(row["exit_price"]),
                market_return_pct=Decimal(row["market_return_pct"]),
                directional_return_pct=Decimal(row["directional_return_pct"]),
                label=OutcomeLabel(row["label"]),
            )
            for row in outcome_rows
        )
        return forecasts, outcomes
