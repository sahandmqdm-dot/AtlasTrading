import sqlite3
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS market_events(
 event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
 market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
 received_at TEXT NOT NULL, available_at TEXT NOT NULL, observed_at TEXT NOT NULL,
 source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
 sequence TEXT, snapshot_id TEXT, is_backfill INTEGER NOT NULL,
 raw_payload_hash TEXT, clock_authority_evidence_id TEXT,
 inserted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE INDEX IF NOT EXISTS ix_events_market_time ON market_events(venue,symbol,kind,exchange_ts_ms);
CREATE INDEX IF NOT EXISTS ix_events_received ON market_events(received_at);
CREATE TABLE IF NOT EXISTS ingestion_runs(run_id TEXT PRIMARY KEY,venue TEXT NOT NULL,
 started_at TEXT NOT NULL,finished_at TEXT,status TEXT NOT NULL,
 accepted INTEGER NOT NULL DEFAULT 0,rejected INTEGER NOT NULL DEFAULT 0,error TEXT);
CREATE TABLE IF NOT EXISTS quality_issues(issue_id INTEGER PRIMARY KEY AUTOINCREMENT,
 event_id TEXT,detected_at TEXT NOT NULL,severity TEXT NOT NULL,code TEXT NOT NULL,
 details_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_quality_event_code ON quality_issues(event_id,code);
CREATE TABLE IF NOT EXISTS transfer_batches(batch_id TEXT PRIMARY KEY,path TEXT NOT NULL,
 sha256 TEXT NOT NULL,byte_count INTEGER NOT NULL,created_at TEXT NOT NULL,
 status TEXT NOT NULL,ack_at TEXT);
CREATE TABLE IF NOT EXISTS symbol_health(
 venue TEXT NOT NULL,symbol TEXT NOT NULL,market_type TEXT NOT NULL,
 status TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,
 messages INTEGER NOT NULL DEFAULT 0,accepted INTEGER NOT NULL DEFAULT 0,
 gaps INTEGER NOT NULL DEFAULT 0,resnapshots INTEGER NOT NULL DEFAULT 0,
 last_sequence TEXT,last_event_ms INTEGER,last_error TEXT,
 updated_at TEXT NOT NULL,
 PRIMARY KEY(venue,symbol,market_type));
CREATE INDEX IF NOT EXISTS ix_symbol_health_status
 ON symbol_health(venue,status,symbol);
CREATE TABLE IF NOT EXISTS ticker_state(
 venue TEXT NOT NULL,
 symbol TEXT NOT NULL,
 market_type TEXT NOT NULL,
 payload_hash TEXT NOT NULL,
 payload_json TEXT NOT NULL,
 exchange_ts_ms INTEGER NOT NULL,
 observed_at TEXT NOT NULL,
 available_at TEXT NOT NULL,
 received_at TEXT NOT NULL,
 source TEXT NOT NULL,
 sequence TEXT,
 last_event_id TEXT,
 last_change_received_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 PRIMARY KEY(venue,symbol,market_type)
);
CREATE INDEX IF NOT EXISTS ix_ticker_state_available
 ON ticker_state(venue,available_at,symbol);
"""


class EventStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA busy_timeout=10000")
            connection.executescript(SCHEMA)
            self._migrate_lineage_columns(connection)

    @contextmanager
    def connect(self):
        """Yield a transaction-scoped SQLite connection and always close it.

        sqlite3.Connection's built-in context manager commits/rolls back but does
        not close the handle. Explicit closure is required for Windows file locks.
        """
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=10000")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _migrate_lineage_columns(connection):
        columns = {row[1] for row in connection.execute("PRAGMA table_info(market_events)")}
        if "raw_payload_hash" not in columns:
            connection.execute("ALTER TABLE market_events ADD COLUMN raw_payload_hash TEXT")
        if "clock_authority_evidence_id" not in columns:
            connection.execute(
                "ALTER TABLE market_events ADD COLUMN clock_authority_evidence_id TEXT"
            )

    def append(self, event):
        result = self.append_many([event])[0]
        return bool(result["accepted"])

    def record_quality(self, event_id, codes, details=None):
        import json

        from .domain import utc_now

        body = json.dumps(details or {}, sort_keys=True, separators=(",", ":"))
        with self.connect() as connection:
            for code in codes:
                connection.execute(
                    """INSERT INTO quality_issues(event_id,detected_at,severity,code,details_json)
                       SELECT ?,?,?,?,?
                       WHERE NOT EXISTS (
                           SELECT 1 FROM quality_issues
                           WHERE event_id IS ? AND code=? AND details_json=?
                       )""",
                    (event_id, utc_now(), "WARN", code, body, event_id, code, body),
                )

    def schema_check(self):
        """Cheap hot-path check; deliberately does not scan live SQLite pages."""
        required = {
            "event_id",
            "venue",
            "symbol",
            "market_type",
            "kind",
            "received_at",
            "available_at",
            "observed_at",
            "source",
            "payload_json",
            "schema_version",
            "is_backfill",
            "raw_payload_hash",
            "clock_authority_evidence_id",
        }
        with self.connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_events'"
            ).fetchone()
            if exists is None:
                return "market_events_table_missing"
            columns = {row[1] for row in connection.execute("PRAGMA table_info(market_events)")}
            missing = required - columns
            if missing:
                return "market_events_columns_missing:" + ",".join(sorted(missing))
            connection.execute("SELECT 1 FROM market_events LIMIT 1").fetchone()
            return "ok"

    def integrity_check(self):
        """Full page check for offline maintenance/backup copies only."""
        with self.connect() as connection:
            return connection.execute("PRAGMA quick_check").fetchone()[0]

    def upsert_symbol_health(self, rows):
        from .domain import utc_now

        now = utc_now()
        values = []
        for row in rows:
            values.append(
                (
                    row["venue"],
                    row["symbol"],
                    row.get("market_type", "PERPETUAL"),
                    row["status"],
                    int(row.get("attempts", 0)),
                    int(row.get("messages", 0)),
                    int(row.get("accepted", 0)),
                    int(row.get("gaps", 0)),
                    int(row.get("resnapshots", 0)),
                    str(row["last_sequence"]) if row.get("last_sequence") is not None else None,
                    int(row["last_event_ms"]) if row.get("last_event_ms") is not None else None,
                    str(row["last_error"])[:500] if row.get("last_error") else None,
                    now,
                )
            )
        if not values:
            return 0
        with self.connect() as connection:
            connection.executemany(
                """
                INSERT INTO symbol_health(
                    venue,symbol,market_type,status,attempts,messages,accepted,
                    gaps,resnapshots,last_sequence,last_event_ms,last_error,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(venue,symbol,market_type) DO UPDATE SET
                    status=excluded.status,attempts=excluded.attempts,
                    messages=excluded.messages,accepted=excluded.accepted,
                    gaps=excluded.gaps,resnapshots=excluded.resnapshots,
                    last_sequence=excluded.last_sequence,last_event_ms=excluded.last_event_ms,
                    last_error=excluded.last_error,updated_at=excluded.updated_at
                """,
                values,
            )
        return len(values)

    def append_many(self, events, max_age_ms=5000):
        """Validate and append a bounded event batch in one SQLite transaction.

        Events with valid market timestamps but missing PIT lineage remain stored
        for monitoring; their PIT eligibility is explicitly false and blockers
        are recorded separately.
        """
        import json
        from datetime import datetime

        from .domain import utc_now
        from .quality import validate_event

        items = list(events)
        if not items:
            return []
        reference = datetime.now(UTC)
        results = [None] * len(items)
        accepted = []
        rejected = []
        for index, event in enumerate(items):
            quality = validate_event(event, now=reference, max_age_ms=max_age_ms)
            if quality.accepted:
                accepted.append((index, event, event.as_record(), quality))
            else:
                reasons = tuple(quality.reasons)
                results[index] = {
                    "accepted": False,
                    "duplicate": False,
                    "reasons": reasons,
                    "pit_eligible": False,
                    "pit_reasons": quality.pit_reasons,
                }
                rejected.append((event.event_id, reasons))

        with self.connect() as connection:
            for index, _event, record, quality in accepted:
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO market_events
                    (event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
                     available_at,observed_at,source,payload_json,schema_version,sequence,
                     snapshot_id,is_backfill,raw_payload_hash,clock_authority_evidence_id)
                    VALUES (:event_id,:venue,:symbol,:market_type,:kind,:exchange_ts_ms,
                     :received_at,:available_at,:observed_at,:source,:payload_json,
                     :schema_version,:sequence,:snapshot_id,:is_backfill,
                     :raw_payload_hash,:clock_authority_evidence_id)
                    """,
                    record,
                )
                results[index] = {
                    "accepted": cursor.rowcount == 1,
                    "duplicate": cursor.rowcount != 1,
                    "reasons": (),
                    "pit_eligible": quality.pit_eligible,
                    "pit_reasons": quality.pit_reasons,
                }

            detected = utc_now()
            for event_id, reasons in rejected:
                for code in reasons:
                    connection.execute(
                        """
                        INSERT INTO quality_issues(
                            event_id,detected_at,severity,code,details_json
                        )
                        SELECT ?,?,?,?,?
                        WHERE NOT EXISTS (
                            SELECT 1 FROM quality_issues WHERE event_id=? AND code=?
                        )
                        """,
                        (
                            event_id,
                            detected,
                            "WARN",
                            code,
                            json.dumps({"reasons": list(reasons)}),
                            event_id,
                            code,
                        ),
                    )

            for _index, event, _, quality in accepted:
                if quality.pit_eligible:
                    continue
                for code in quality.pit_reasons:
                    connection.execute(
                        """
                        INSERT INTO quality_issues(
                            event_id,detected_at,severity,code,details_json
                        )
                        SELECT ?,?,?,?,?
                        WHERE NOT EXISTS (
                            SELECT 1 FROM quality_issues WHERE event_id=? AND code=?
                        )
                        """,
                        (
                            event.event_id,
                            detected,
                            "BLOCKER",
                            code,
                            json.dumps({"pit_reasons": list(quality.pit_reasons)}),
                            event.event_id,
                            code,
                        ),
                    )
        return results

    def append_ticker_snapshots(self, events, max_age_ms=5000):
        """Upsert current ticker state and append history only when market values change."""
        import hashlib
        import json
        from datetime import datetime

        from .domain import utc_now
        from .quality import validate_event

        items = list(events)
        if not items:
            return {
                "received": 0,
                "state_updated": 0,
                "events_inserted": 0,
                "unchanged": 0,
                "duplicates": 0,
                "rejected": 0,
                "reasons": {},
            }

        reference = datetime.now(UTC)
        validated = []
        rejected = []
        reasons_count = {}
        for event in items:
            if str(event.kind) != "TICKER" or str(event.market_type) != "PERPETUAL":
                rejected.append((event.event_id, ("INVALID_TICKER_EVENT_TYPE",)))
                reasons_count["INVALID_TICKER_EVENT_TYPE"] = (
                    reasons_count.get("INVALID_TICKER_EVENT_TYPE", 0) + 1
                )
                continue
            quality = validate_event(event, now=reference, max_age_ms=max_age_ms)
            if not quality.accepted:
                reasons = tuple(quality.reasons)
                rejected.append((event.event_id, reasons))
                for code in reasons:
                    reasons_count[code] = reasons_count.get(code, 0) + 1
                continue
            payload_object = json.loads(event.payload_json)
            if isinstance(payload_object, dict):
                state_payload = dict(payload_object)
                state_payload.pop("_timestamp_metadata", None)
                state_payload.pop("_clock_authority_evidence", None)
            else:
                state_payload = payload_object
            state_payload_json = json.dumps(
                state_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            payload_hash = hashlib.sha256(state_payload_json.encode("utf-8")).hexdigest()
            validated.append((event, event.as_record(), payload_hash, state_payload_json, quality))

        inserted = unchanged = duplicates = state_updated = 0
        with self.connect() as connection:
            detected = utc_now()
            for event_id, reasons in rejected:
                for code in reasons:
                    connection.execute(
                        """INSERT INTO quality_issues(
                           event_id,detected_at,severity,code,details_json)
                           SELECT ?,?,?,?,?
                           WHERE NOT EXISTS (
                               SELECT 1 FROM quality_issues
                               WHERE event_id=? AND code=?
                           )""",
                        (
                            event_id,
                            detected,
                            "WARN",
                            code,
                            json.dumps({"reasons": list(reasons)}, separators=(",", ":")),
                            event_id,
                            code,
                        ),
                    )

            for event, _, _, _, quality in validated:
                for code in quality.pit_reasons:
                    connection.execute(
                        """INSERT INTO quality_issues(
                            event_id,detected_at,severity,code,details_json
                        )
                        SELECT ?,?,?,?,?
                        WHERE NOT EXISTS (
                            SELECT 1 FROM quality_issues WHERE event_id=? AND code=?
                        )""",
                        (
                            event.event_id,
                            detected,
                            "BLOCKER",
                            code,
                            json.dumps({"pit_reasons": list(quality.pit_reasons)}),
                            event.event_id,
                            code,
                        ),
                    )

            for event, record, payload_hash, state_payload_json, _quality in validated:
                old = connection.execute(
                    """SELECT payload_hash,last_event_id,last_change_received_at
                       FROM ticker_state
                       WHERE venue=? AND symbol=? AND market_type=?""",
                    (event.venue, event.symbol, event.market_type),
                ).fetchone()
                changed = old is None or old["payload_hash"] != payload_hash
                last_event_id = old["last_event_id"] if old else None
                last_change = old["last_change_received_at"] if old else event.received_at

                if changed:
                    cursor = connection.execute(
                        """INSERT OR IGNORE INTO market_events
                        (event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
                         available_at,observed_at,source,payload_json,schema_version,sequence,
                         snapshot_id,is_backfill,raw_payload_hash,clock_authority_evidence_id)
                        VALUES (:event_id,:venue,:symbol,:market_type,:kind,:exchange_ts_ms,
                         :received_at,:available_at,:observed_at,:source,:payload_json,
                         :schema_version,:sequence,:snapshot_id,:is_backfill,
                         :raw_payload_hash,:clock_authority_evidence_id)""",
                        record,
                    )
                    if cursor.rowcount == 1:
                        inserted += 1
                        last_event_id = event.event_id
                        last_change = event.received_at
                    else:
                        duplicates += 1
                else:
                    unchanged += 1

                connection.execute(
                    """INSERT INTO ticker_state(
                        venue,symbol,market_type,payload_hash,payload_json,exchange_ts_ms,
                        observed_at,available_at,received_at,source,sequence,last_event_id,
                        last_change_received_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(venue,symbol,market_type) DO UPDATE SET
                        payload_hash=excluded.payload_hash,
                        payload_json=excluded.payload_json,
                        exchange_ts_ms=excluded.exchange_ts_ms,
                        observed_at=excluded.observed_at,
                        available_at=excluded.available_at,
                        received_at=excluded.received_at,
                        source=excluded.source,
                        sequence=excluded.sequence,
                        last_event_id=excluded.last_event_id,
                        last_change_received_at=excluded.last_change_received_at,
                        updated_at=excluded.updated_at""",
                    (
                        event.venue,
                        event.symbol,
                        event.market_type,
                        payload_hash,
                        state_payload_json,
                        event.exchange_ts_ms,
                        event.observed_at,
                        event.available_at,
                        event.received_at,
                        event.source,
                        event.sequence,
                        last_event_id,
                        last_change,
                        event.received_at,
                    ),
                )
                state_updated += 1

        return {
            "received": len(items),
            "state_updated": state_updated,
            "events_inserted": inserted,
            "unchanged": unchanged,
            "duplicates": duplicates,
            "rejected": len(rejected),
            "reasons": reasons_count,
        }
