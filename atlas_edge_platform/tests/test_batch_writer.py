import asyncio
from datetime import datetime,timezone
from atlas_edge.storage import EventStore
from atlas_edge.batch_writer import AsyncBatchEventSink

def book(symbol,ts=None,sequence="1"):
    ts=ts or int(datetime.now(timezone.utc).timestamp()*1000)
    return {"venue":"gate","symbol":symbol,"market_type":"PERPETUAL",
        "bids":[["100","1"]],"asks":[["101","1"]],"exchange_ts_ms":ts,
        "sequence":sequence,"snapshot_id":sequence,"source":"unit-test",
        "sequence_valid":True}

def test_batch_writer_persists_multiple_events_in_batches(tmp_path):
    store=EventStore(tmp_path/"batch.sqlite3")
    async def run():
        sink=AsyncBatchEventSink(store,batch_size=4,flush_interval=0.02,queue_size=32)
        await sink.start()
        results=await asyncio.gather(*(sink(book(f"COIN{i}_USDT",sequence=str(i))) for i in range(12)))
        await sink.close()
        return sink.stats,results
    stats,results=asyncio.run(run())
    assert len(results)==12 and all(x["accepted"] for x in results)
    assert stats.accepted==12 and stats.batches<12
    with store.connect() as c:
        assert c.execute("select count(*) from market_events").fetchone()[0]==12
    assert store.integrity_check()=="ok"

def test_batch_writer_rejects_stale_and_records_quality(tmp_path):
    store=EventStore(tmp_path/"stale.sqlite3")
    async def run():
        sink=AsyncBatchEventSink(store,batch_size=2,flush_interval=0.01,max_age_ms=100)
        await sink.start()
        result=await sink(book("BTCUSDT",ts=1))
        await sink.close()
        return sink.stats,result
    stats,result=asyncio.run(run())
    assert result["accepted"] is False and "STALE_EVENT" in result["reasons"]
    assert stats.rejected==1
    with store.connect() as c:
        assert c.execute("select count(*) from market_events").fetchone()[0]==0
        assert c.execute("select count(*) from quality_issues").fetchone()[0]==1

def test_batch_writer_deduplicates_identical_event(tmp_path):
    store=EventStore(tmp_path/"duplicate.sqlite3")
    async def run():
        sink=AsyncBatchEventSink(store,batch_size=4,flush_interval=0.01)
        await sink.start()
        b=book("BTCUSDT",sequence="99")
        first=await sink(b); second=await sink(b)
        await sink.close()
        return sink.stats,first,second
    stats,first,second=asyncio.run(run())
    assert first["accepted"] is True
    assert second["duplicate"] is True
    assert stats.accepted==1 and stats.duplicates==1
    with store.connect() as c:
        assert c.execute("select count(*) from market_events").fetchone()[0]==1

def test_batch_writer_requires_start(tmp_path):
    sink=AsyncBatchEventSink(EventStore(tmp_path/"not-started.sqlite3"))
    async def run():
        try: await sink(book("BTCUSDT"))
        except RuntimeError: return True
        return False
    assert asyncio.run(run())


def test_batch_writer_persists_bounded_top_depth_and_policy_metadata(tmp_path):
    store=EventStore(tmp_path/"top-depth.sqlite3")
    async def run():
        sink=AsyncBatchEventSink(store,batch_size=2,flush_interval=0.01)
        await sink.start()
        levels=[[str(100-i), "1"] for i in range(10)]
        asks=[[str(101+i), "2"] for i in range(10)]
        payload={
            "venue":"gate","symbol":"BTC_USDT","market_type":"PERPETUAL",
            "bids":levels,"asks":asks,"exchange_ts_ms":int(datetime.now(timezone.utc).timestamp()*1000),
            "available_at_ms":int(datetime.now(timezone.utc).timestamp()*1000),
            "sequence":"100","snapshot_id":"100","source":"websocket_incremental",
            "sequence_valid":True,"persist_depth":5,"sampling_interval_ms":1000,
        }
        result=await sink(payload)
        await sink.close()
        return result
    result=asyncio.run(run())
    assert result["accepted"] is True
    with store.connect() as db:
        row=db.execute("SELECT payload_json FROM market_events").fetchone()
        import json
        saved=json.loads(row["payload_json"])
        assert len(saved["bids"])==5 and len(saved["asks"])==5
        assert saved["persisted_depth_levels"]==5
        assert saved["source_depth_levels"]==10
        assert saved["sampling_interval_ms"]==1000
        assert saved["snapshot_policy"]=="coalesced_full_book"