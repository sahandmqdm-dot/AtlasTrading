import hashlib
import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from .clock import ClockAuthority
from .domain import clock_sync_status

DB = Path('/home/atlasops/futures-collector/atlas_edge_platform/state/edge_events.sqlite3')
_CLOCK_AUTHORITY = ClockAuthority()


def utc(value):
    if value is None or not str(value).strip():
        raise ValueError("INVALID_TIMESTAMP:missing")
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError) as exc:
        raise ValueError("INVALID_TIMESTAMP:parse_failed") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("TIMEZONE_UNKNOWN:timezone_required")
    return parsed.astimezone(UTC).isoformat()


def _host_timezone():
    try:
        value = Path("/etc/timezone").read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        pass
    return "UNKNOWN"


def _trusted_clock_sample(timeout_seconds=5.0):
    """Wait briefly for asynchronous Chrony evidence; never emit fake trusted evidence."""
    deadline = time.monotonic() + timeout_seconds
    sample = _CLOCK_AUTHORITY.sample()
    while not sample.trusted and time.monotonic() < deadline:
        time.sleep(0.1)
        sample = _CLOCK_AUTHORITY.sample()
    if not sample.trusted:
        raise RuntimeError("CLOCK_AUTHORITY_NOT_TRUSTED:quality_bridge_write_blocked")
    return sample


def reconcile_acknowledged(db, now):
    missing = db.execute("""SELECT q.event_id FROM quality_bridge_state q
 LEFT JOIN market_events m ON m.event_id=q.event_id
 WHERE q.status='PENDING' AND m.event_id IS NULL""").fetchall()
    if missing:
        db.executemany(
            "UPDATE quality_bridge_state SET status='ACKED',updated_at=? "
            "WHERE event_id=? AND status='PENDING'",
            [(now, row[0]) for row in missing],
        )
    return len(missing)


def event_timestamps(observed_at, now=None):
    observed_utc = utc(observed_at)
    observed = datetime.fromisoformat(observed_utc)
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("TIMEZONE_UNKNOWN:collector_clock_timezone_required")
    current = current.astimezone(UTC)
    if current < observed:
        raise ValueError("CLOCK_REGRESSION:observed_at_after_collector_now")
    stamp = current.isoformat()
    return stamp, stamp


def event(db, eid, venue, symbol, market_type, kind, exchange_ts_ms,
          now, observed_at, payload, sequence=None):
    observed_utc = utc(observed_at)
    sample = _trusted_clock_sample()
    if not sample.trusted:
        raise RuntimeError("CLOCK_AUTHORITY_NOT_TRUSTED:quality_bridge_write_blocked")
    current = datetime.fromisoformat(utc(sample.utc))
    available, received = event_timestamps(observed_at, current)
    if market_type not in {'SPOT', 'MARGIN', 'PERPETUAL', 'UNKNOWN'}:
        market_type = 'UNKNOWN'

    raw_payload_json = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    raw_payload_hash = hashlib.sha256(raw_payload_json.encode("utf-8")).hexdigest()
    stored_payload = dict(payload) if isinstance(payload, dict) else {
        "_source_payload": payload
    }
    stored_payload["_timestamp_metadata"] = {
        "timestamp_timezone": "UTC",
        "timestamp_sources": {
            "observed_at": (
                "QUALITY_ISSUE_DETECTED_AT" if kind == "QUALITY_ISSUE"
                else "SYMBOL_HEALTH_UPDATED_AT"
            ),
            "available_at": "COLLECTOR_SYSTEM_CLOCK",
            "received_at": "COLLECTOR_SYSTEM_CLOCK",
        },
        "host_timezone": _host_timezone(),
        "clock_source": sample.source,
        "clock_sync_status": clock_sync_status(sample),
        "clock_authority_evidence_id": sample.evidence_id,
        "clock_authority_trusted": sample.trusted,
        "clock_authority_source": sample.source,
        "clock_authority_monotonic_ns": sample.monotonic_ns,
        "raw_timestamps": {
            "observed_at": str(observed_at),
            "available_at": available,
            "received_at": received,
        },
    }
    stored_payload["_clock_authority_evidence"] = sample.evidence

    db.execute(
        'insert or ignore into market_events(event_id,venue,symbol,market_type,kind,'
        'exchange_ts_ms,received_at,available_at,observed_at,source,payload_json,'
        'schema_version,sequence,snapshot_id,is_backfill,raw_payload_hash,'
        'clock_authority_evidence_id,inserted_at) '
        'values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (
            eid, str(venue), str(symbol), market_type, kind, exchange_ts_ms,
            received, available, observed_utc, 'vps-quality-bridge',
            json.dumps(stored_payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False),
            1, None if sequence is None else str(sequence), None, 0,
            raw_payload_hash, sample.evidence_id, received,
        ),
    )


def main():
    db = sqlite3.connect(DB, timeout=120)
    db.execute('pragma busy_timeout=120000')
    now = datetime.now(UTC).isoformat()
    db.execute(
        'create table if not exists quality_bridge_state('
        'event_id text primary key,source_type text not null,source_key text not null,'
        "status text not null check(status in ('PENDING','ACKED')),updated_at text not null)"
    )
    names = [
        'venue', 'symbol', 'market_type', 'status', 'attempts', 'messages',
        'accepted', 'gaps', 'resnapshots', 'last_sequence', 'last_event_ms',
        'last_error', 'updated_at',
    ]
    db.commit()
    db.execute('BEGIN IMMEDIATE')
    quality_count = health_count = 0
    acknowledged = reconcile_acknowledged(db, now)

    for issue_id, source_event_id, detected, severity, code, details in db.execute(
        'select issue_id,event_id,detected_at,severity,code,details_json '
        'from quality_issues order by issue_id'
    ).fetchall():
        event_id = 'edge-quality-' + str(issue_id)
        state = db.execute(
            'select status from quality_bridge_state where event_id=?', (event_id,)
        ).fetchone()
        if state and state[0] == 'ACKED':
            continue
        if state and not db.execute(
            'select 1 from market_events where event_id=?', (event_id,)
        ).fetchone():
            db.execute(
                "update quality_bridge_state set status='ACKED',updated_at=? where event_id=?",
                (now, event_id),
            )
            acknowledged += 1
            continue
        if state:
            continue
        payload = {
            'issue_id': issue_id,
            'source_event_id': source_event_id,
            'severity': severity,
            'code': code,
            'details': json.loads(details or '{}'),
        }
        details_payload = payload['details'] if isinstance(payload['details'], dict) else {}
        observed = utc(detected)
        event(
            db, event_id, details_payload.get('venue', 'UNKNOWN'),
            details_payload.get('symbol', 'UNKNOWN'),
            str(details_payload.get('market_type', 'UNKNOWN')).upper(),
            'QUALITY_ISSUE', None, now, observed, payload, issue_id,
        )
        db.execute(
            'insert into quality_bridge_state values(?,?,?,?,?)',
            (event_id, 'QUALITY_ISSUE', str(issue_id), 'PENDING', now),
        )
        quality_count += 1

    for row in db.execute('select ' + ','.join(names) + ' from symbol_health').fetchall():
        item = dict(zip(names, row, strict=False))
        observed = utc(item['updated_at'])
        hour = observed[:13]
        identity = '|'.join(
            str(item[key]) for key in ('venue', 'symbol', 'market_type')
        ) + '|' + hour + '|lineage_v1'
        event_id = 'edge-health-' + hashlib.sha256(identity.encode()).hexdigest()
        state = db.execute(
            'select status from quality_bridge_state where event_id=?', (event_id,)
        ).fetchone()
        if state and state[0] == 'ACKED':
            continue
        if state and not db.execute(
            'select 1 from market_events where event_id=?', (event_id,)
        ).fetchone():
            db.execute(
                "update quality_bridge_state set status='ACKED',updated_at=? where event_id=?",
                (now, event_id),
            )
            acknowledged += 1
            continue
        if state:
            continue
        event(
            db, event_id, item['venue'], item['symbol'],
            str(item['market_type'] or 'UNKNOWN').upper(), 'SYMBOL_HEALTH',
            item['last_event_ms'], now, observed, item, item['last_sequence'],
        )
        db.execute(
            'insert into quality_bridge_state values(?,?,?,?,?)',
            (
                event_id, 'SYMBOL_HEALTH',
                str(item['venue']) + '|' + str(item['symbol']), 'PENDING', now,
            ),
        )
        health_count += 1

    db.commit()
    print(json.dumps({
        'quality_events_queued': quality_count,
        'health_events_queued': health_count,
        'acknowledged_since_last_run': acknowledged,
        'bridge_pending': db.execute(
            "select count(*) from quality_bridge_state where status='PENDING'"
        ).fetchone()[0],
        'source_quality_rows': db.execute(
            'select count(*) from quality_issues'
        ).fetchone()[0],
        'source_health_rows': db.execute(
            'select count(*) from symbol_health'
        ).fetchone()[0],
    }, sort_keys=True))
    db.close()


if __name__ == '__main__':
    main()
