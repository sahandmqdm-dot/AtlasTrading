"""Append-only SQLite registry for reproducible, research-only experiments."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from atlas.research.experiment_integrity import ExperimentIdentity, sha256_json


@dataclass(frozen=True, slots=True)
class ExperimentRecord:
    fingerprint: str
    identity: dict[str, Any]
    status: str
    result: dict[str, Any] | None
    created_at: str
    updated_at: str


class ExperimentRegistry:
    """Persist experiment inputs and outcomes; never executes strategies or orders."""

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS experiments (
        fingerprint TEXT PRIMARY KEY,
        identity_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('REGISTERED','COMPLETED','REJECTED')),
        result_json TEXT,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    );
    CREATE INDEX IF NOT EXISTS idx_experiments_created ON experiments(created_at DESC);
    CREATE TABLE IF NOT EXISTS validation_audits (
        audit_id TEXT PRIMARY KEY,
        experiment_fingerprint TEXT NOT NULL REFERENCES experiments(fingerprint),
        holdout_id TEXT NOT NULL UNIQUE,
        report_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    );
    CREATE INDEX IF NOT EXISTS idx_validation_audits_experiment ON validation_audits(experiment_fingerprint, created_at DESC);
    CREATE TABLE IF NOT EXISTS holdout_reservations (
        holdout_id TEXT PRIMARY KEY,
        dataset_hash TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        start_utc TEXT NOT NULL,
        end_utc TEXT NOT NULL,
        experiment_fingerprint TEXT NOT NULL REFERENCES experiments(fingerprint),
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    );
    CREATE INDEX IF NOT EXISTS idx_holdout_reservations_overlap
        ON holdout_reservations(dataset_hash, timeframe, start_utc, end_utc);
    """

    def __init__(self, database_path: str | Path, *, dataset_registry=None):
        self.database_path = str(database_path)
        self.dataset_registry = dataset_registry
        if self.database_path != ':memory:':
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(self._SCHEMA)

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA busy_timeout=10000')
        return connection

    @staticmethod
    def _identity_payload(identity: ExperimentIdentity) -> dict[str, Any]:
        if not isinstance(identity, ExperimentIdentity):
            raise TypeError('identity must be an ExperimentIdentity')
        return {
            'model_version': identity.model_version,
            'strategy_version': identity.strategy_version,
            'dataset_id': identity.dataset_id,
            'dataset_hash': identity.dataset_hash.lower(),
            'feature_version': identity.feature_version,
            'parameters': json.loads(identity._parameters_snapshot),
            'validation_method': identity.validation_method,
            'cost_model': identity.cost_model,
            'parameter_hash': identity.parameter_hash,
            'fingerprint': identity.fingerprint,
        }

    def register(self, identity: ExperimentIdentity) -> ExperimentRecord:
        payload = self._identity_payload(identity)
        if self.dataset_registry is not None:
            verified = self.dataset_registry.require_registered(identity.dataset_hash.lower())
            manifest = verified["manifest"]
            if manifest["dataset_id"] != identity.dataset_id:
                raise ValueError("Experiment dataset_id does not match registered snapshot")
        encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO experiments(fingerprint, identity_json, status) VALUES (?, ?, 'REGISTERED')",
                (identity.fingerprint, encoded),
            )
            row = connection.execute('SELECT * FROM experiments WHERE fingerprint=?', (identity.fingerprint,)).fetchone()
        return self._record(row)

    def complete(self, fingerprint: str, result: dict[str, Any]) -> ExperimentRecord:
        if not isinstance(fingerprint, str) or len(fingerprint) != 64:
            raise ValueError('fingerprint must be a SHA-256 hex digest')
        if any(ch not in '0123456789abcdef' for ch in fingerprint.lower()):
            raise ValueError('fingerprint must be a SHA-256 hex digest')
        if not isinstance(result, dict):
            raise TypeError('result must be a dictionary')
        encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), allow_nan=False)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE experiments SET status='COMPLETED', result_json=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE fingerprint=? AND status='REGISTERED'",
                (encoded, fingerprint.lower()),
            )
            if cursor.rowcount == 0:
                row = connection.execute('SELECT * FROM experiments WHERE fingerprint=?', (fingerprint.lower(),)).fetchone()
                if row is None:
                    raise KeyError('experiment is not registered')
                if row['status'] != 'COMPLETED' or row['result_json'] != encoded:
                    raise ValueError('completed experiments are immutable')
            row = connection.execute('SELECT * FROM experiments WHERE fingerprint=?', (fingerprint.lower(),)).fetchone()
        return self._record(row)

    @staticmethod
    def canonical_holdout_id(holdout_spec: dict[str, Any]) -> str:
        """Derive a stable single-use ID from immutable data and exact OOS bounds."""
        if not isinstance(holdout_spec, dict):
            raise TypeError("holdout_spec must be a dictionary")
        required = {"dataset_hash", "start", "end", "timeframe", "split_version"}
        if set(holdout_spec) != required:
            raise ValueError(f"holdout_spec must contain exactly: {sorted(required)}")
        dataset_hash = holdout_spec["dataset_hash"]
        if not isinstance(dataset_hash, str) or len(dataset_hash) != 64 or any(
            ch not in "0123456789abcdef" for ch in dataset_hash.lower()
        ):
            raise ValueError("holdout dataset_hash must be a SHA-256 hex digest")
        parsed = {}
        from datetime import timezone
        for key in ("start", "end"):
            value = holdout_spec[key]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"holdout {key} must be an ISO-8601 timestamp")
            try:
                stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"holdout {key} must be an ISO-8601 timestamp") from exc
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError(f"holdout {key} must include a timezone")
            parsed[key] = stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if parsed["start"] >= parsed["end"]:
            raise ValueError("holdout start must precede end")
        timeframe = holdout_spec["timeframe"]
        split_version = holdout_spec["split_version"]
        if not isinstance(timeframe, str) or not timeframe.strip() or not isinstance(split_version, str) or not split_version.strip():
            raise ValueError("timeframe and split_version must be non-empty strings")
        canonical = {"dataset_hash": dataset_hash.lower(), "start": parsed["start"],
                     "end": parsed["end"], "timeframe": timeframe.strip().lower(),
                     "split_version": split_version.strip()}
        return sha256_json(canonical)

    def reserve_holdout(self, fingerprint: str, holdout_spec: dict[str, Any]) -> dict[str, Any]:
        """Reserve an OOS interval before evaluation; overlapping reservations fail closed."""
        if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(
            ch not in "0123456789abcdef" for ch in fingerprint.lower()
        ):
            raise ValueError("fingerprint must be a SHA-256 hex digest")
        holdout_id = self.canonical_holdout_id(holdout_spec)
        from datetime import datetime, timezone
        start = datetime.fromisoformat(holdout_spec["start"].replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        end = datetime.fromisoformat(holdout_spec["end"].replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        dataset_hash = holdout_spec["dataset_hash"].lower()
        timeframe = holdout_spec["timeframe"].strip().lower()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            experiment = connection.execute(
                "SELECT 1 FROM experiments WHERE fingerprint=?", (fingerprint.lower(),)
            ).fetchone()
            if experiment is None:
                raise KeyError("experiment is not registered")
            overlap = connection.execute(
                "SELECT holdout_id, experiment_fingerprint FROM holdout_reservations "
                "WHERE dataset_hash=? AND timeframe=? AND start_utc < ? AND end_utc > ? LIMIT 1",
                (dataset_hash, timeframe, end, start),
            ).fetchone()
            if overlap is not None:
                raise ValueError("holdout interval overlaps an already reserved interval")
            connection.execute(
                "INSERT INTO holdout_reservations(holdout_id,dataset_hash,timeframe,start_utc,end_utc,experiment_fingerprint) "
                "VALUES(?,?,?,?,?,?)",
                (holdout_id, dataset_hash, timeframe, start, end, fingerprint.lower()),
            )
        return {"holdout_id": holdout_id, "dataset_hash": dataset_hash, "timeframe": timeframe,
                "start": start, "end": end, "experiment_fingerprint": fingerprint.lower()}

    def get_holdout_reservation(self, holdout_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT holdout_id,dataset_hash,timeframe,start_utc,end_utc,experiment_fingerprint,created_at "
                "FROM holdout_reservations WHERE holdout_id=?", (holdout_id,)
            ).fetchone()
        if row is None:
            return None
        return {"holdout_id": row[0], "dataset_hash": row[1], "timeframe": row[2],
                "start": row[3], "end": row[4], "experiment_fingerprint": row[5], "created_at": row[6]}

    def record_validation(self, fingerprint: str, holdout_spec: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
        """Append a validation audit once per canonical dataset/time interval."""
        if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(
            ch not in "0123456789abcdef" for ch in fingerprint.lower()
        ):
            raise ValueError("fingerprint must be a SHA-256 hex digest")
        holdout_id = self.canonical_holdout_id(holdout_spec)
        if not isinstance(report, dict):
            raise TypeError("report must be a dictionary")
        status = report.get("status")
        if status not in {"REJECTED", "INSUFFICIENT_EVIDENCE", "RESEARCH_ONLY", "VALIDATED_FOR_PAPER"}:
            raise ValueError("report has an invalid research status")
        if report.get("live_execution_authorized") is not False or report.get("paper_execution_authorized") is not False:
            raise ValueError("validation report must not authorize execution")
        encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
        audit_id = sha256_json({"experiment_fingerprint": fingerprint.lower(), "holdout_id": holdout_id, "report": report})
        with self._connect() as connection:
            experiment = connection.execute(
                "SELECT status, identity_json FROM experiments WHERE fingerprint=?", (fingerprint.lower(),)
            ).fetchone()
            if experiment is None:
                raise KeyError("experiment is not registered")
            if experiment["status"] != "COMPLETED":
                raise ValueError("only completed experiments can be validated")
            identity = json.loads(experiment["identity_json"])
            dataset = report.get("dataset")
            if not isinstance(dataset, dict) or dataset.get("dataset_hash") != identity.get("dataset_hash"):
                raise ValueError("validation dataset hash does not match registered experiment")
            if holdout_spec["dataset_hash"].lower() != identity.get("dataset_hash"):
                raise ValueError("holdout dataset hash does not match registered experiment")
            holdout_report = report.get("holdout")
            if not isinstance(holdout_report, dict):
                raise ValueError("validation report must include holdout metadata")
            for key in ("start", "end", "timeframe", "split_version"):
                if holdout_report.get(key) != holdout_spec[key]:
                    raise ValueError(f"validation holdout {key} does not match canonical holdout specification")
            reservation = connection.execute(
                "SELECT experiment_fingerprint FROM holdout_reservations WHERE holdout_id=?", (holdout_id,)
            ).fetchone()
            if reservation is None or reservation[0] != fingerprint.lower():
                raise ValueError("holdout interval must be reserved by this experiment before evaluation")
            try:
                connection.execute(
                    "INSERT INTO validation_audits(audit_id, experiment_fingerprint, holdout_id, report_json) VALUES (?, ?, ?, ?)",
                    (audit_id, fingerprint.lower(), holdout_id, encoded),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("this dataset/timeframe/holdout interval has already been consumed") from exc
        return {"audit_id": audit_id, "experiment_fingerprint": fingerprint.lower(),
                "holdout_id": holdout_id, "report": json.loads(encoded)}

    def validation_audits(self, fingerprint: str) -> tuple[dict[str, Any], ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT audit_id, experiment_fingerprint, holdout_id, report_json, created_at "
                "FROM validation_audits WHERE experiment_fingerprint=? ORDER BY created_at, audit_id",
                (fingerprint.lower(),),
            ).fetchall()
        return tuple({"audit_id": row["audit_id"], "experiment_fingerprint": row["experiment_fingerprint"],
                      "holdout_id": row["holdout_id"], "report": json.loads(row["report_json"]),
                      "created_at": row["created_at"]} for row in rows)

    def get(self, fingerprint: str) -> ExperimentRecord | None:
        with self._connect() as connection:
            row = connection.execute('SELECT * FROM experiments WHERE fingerprint=?', (fingerprint,)).fetchone()
        return self._record(row) if row else None

    def list(self, *, limit: int = 100, status: str | None = None) -> tuple[ExperimentRecord, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError('limit must be an integer between 1 and 1000')
        if status is not None and status not in {'REGISTERED', 'COMPLETED', 'REJECTED'}:
            raise ValueError('invalid status')
        with self._connect() as connection:
            if status:
                rows = connection.execute('SELECT * FROM experiments WHERE status=? ORDER BY created_at DESC LIMIT ?', (status, limit)).fetchall()
            else:
                rows = connection.execute('SELECT * FROM experiments ORDER BY created_at DESC LIMIT ?', (limit,)).fetchall()
        return tuple(self._record(row) for row in rows)

    @staticmethod
    def _record(row: sqlite3.Row) -> ExperimentRecord:
        return ExperimentRecord(
            fingerprint=row['fingerprint'], identity=json.loads(row['identity_json']),
            status=row['status'], result=json.loads(row['result_json']) if row['result_json'] else None,
            created_at=row['created_at'], updated_at=row['updated_at'],
        )
