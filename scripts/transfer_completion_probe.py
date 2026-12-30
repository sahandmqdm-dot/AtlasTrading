import json
import sqlite3
import sys

p = sys.argv[1]
c = sqlite3.connect("file:" + p.replace("\\", "/") + "?mode=ro", uri=True, timeout=20)
c.execute("pragma query_only=on")
c.execute("pragma busy_timeout=20000")


def q(s):
    return c.execute(s).fetchone()[0]


d = {
    "atlasall_events": q(
        "select coalesce(sum(event_count),0) from ingestion_batches where batch_id like 'atlasall_%'"
    ),
    "atlaspost_events": q(
        "select coalesce(sum(event_count),0) from ingestion_batches where batch_id like 'atlaspost%'"
    ),
    "catalog_batch": q(
        "select count(*) from catalog_import_batches where batch_id='atlas_catalog_core6_5venues_20261223_v1' and status='IMPORTED'"
    ),
    "catalog_receipt": q(
        "select count(*) from catalog_transfer_receipts where batch_id='atlas_catalog_core6_5venues_20261223_v1'"
    ),
    "catalog_instruments": q(
        "select count(*) from instrument_catalog where source_batch_id='atlas_catalog_core6_5venues_20261223_v1'"
    ),
    "quality_issue_events": q(
        "select count(*) from market_events where kind='QUALITY_ISSUE' and source='vps-quality-bridge'"
    ),
    "health_snapshot_events": q(
        "select count(*) from market_events where kind='SYMBOL_HEALTH' and source='vps-quality-bridge.current_snapshot.v1'"
    ),
}
print(json.dumps(d))
c.close()
