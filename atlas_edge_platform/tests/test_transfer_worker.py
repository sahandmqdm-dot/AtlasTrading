import asyncio
import json
import sqlite3
import time
from pathlib import Path

import pytest

from atlas_edge.transfer_worker import TransferWorker


class FakeTransferManager:
    def __init__(self, spool_dir, failures=0):
        self.spool_dir=Path(spool_dir)
        self.spool_dir.mkdir(parents=True,exist_ok=True)
        self.failures=failures
        self.create_calls=[]
        self.upload_calls=[]

    def create_batch(self,batch_id,max_events):
        self.create_calls.append((batch_id,max_events))
        meta={"batch_id":batch_id,"event_count":max_events,"byte_count":1234}
        (self.spool_dir/(batch_id+".manifest.json")).write_text(
            json.dumps(meta),encoding="utf-8"
        )
        return meta

    def upload_batch(self,batch_id,receiver_url):
        self.upload_calls.append((batch_id,receiver_url))
        if self.failures:
            self.failures-=1
            raise OSError("receiver_offline")
        manifest=self.spool_dir/(batch_id+".manifest.json")
        assert manifest.exists()
        manifest.unlink()
        return {"status":"PURGED_ACKNOWLEDGED_BATCH","batch_id":batch_id}


def make_db(path,count=2):
    db=sqlite3.connect(path)
    db.execute("CREATE TABLE market_events(event_id TEXT PRIMARY KEY, received_at TEXT, payload_json TEXT)")
    db.executemany(
        "INSERT INTO market_events VALUES(?,?,?)",
        [(f"evt-{i}",f"2026-12-21T00:00:{i:02d}+00:00",'{}') for i in range(count)]
    )
    db.commit()
    db.close()


def make_worker(tmp_path,count=2,**kwargs):
    source=tmp_path/"source.sqlite3"
    make_db(source,count)
    spool=tmp_path/"spool"
    manager=FakeTransferManager(spool,failures=kwargs.pop("failures",0))
    worker=TransferWorker(
        source_db=source,spool_dir=spool,stop=asyncio.Event(),
        min_batch_events=kwargs.pop("min_batch_events",1),
        max_batch_events=kwargs.pop("max_batch_events",5),
        max_wait_seconds=kwargs.pop("max_wait_seconds",0),
        poll_interval_seconds=0.01,
        manager=manager,**kwargs
    )
    return worker,manager,source


def test_worker_waits_for_minimum_then_uploads(tmp_path):
    worker,manager,source=make_worker(tmp_path,count=2,min_batch_events=3,max_wait_seconds=10)
    async def run():
        first=await worker.run_once()
        assert first is None
        assert not manager.create_calls
        worker._first_pending_monotonic=time.monotonic()-11
        return await worker.run_once()
    result=asyncio.run(run())
    assert result["status"]=="PURGED_ACKNOWLEDGED_BATCH"
    assert manager.create_calls[0][1]==2
    assert len(manager.upload_calls)==1
    assert worker.stats.events_imported==2
    assert worker.stats.bytes_imported==1234
    assert source.exists()


def test_worker_retries_same_pending_batch_after_network_failure(tmp_path):
    worker,manager,source=make_worker(tmp_path,count=2,failures=1)
    async def run():
        with pytest.raises(OSError,match="receiver_offline"):
            await worker.run_once()
        first_id=manager.create_calls[0][0]
        assert (worker.spool_dir/(first_id+".manifest.json")).exists()
        result=await worker.run_once()
        return first_id,result
    first_id,result=asyncio.run(run())
    assert result["status"]=="PURGED_ACKNOWLEDGED_BATCH"
    assert len(manager.create_calls)==1
    assert [item[0] for item in manager.upload_calls]==[first_id,first_id]
    assert not (worker.spool_dir/(first_id+".manifest.json")).exists()
    assert source.exists()


def test_worker_fails_closed_when_multiple_batches_are_pending(tmp_path):
    worker,manager,source=make_worker(tmp_path,count=2)
    (worker.spool_dir/"batch-one.manifest.json").write_text(
        json.dumps({"batch_id":"batch-one"}),encoding="utf-8"
    )
    (worker.spool_dir/"batch-two.manifest.json").write_text(
        json.dumps({"batch_id":"batch-two"}),encoding="utf-8"
    )
    with pytest.raises(RuntimeError,match="multiple_pending_batches_fail_closed"):
        asyncio.run(worker.run_once())
    assert not manager.create_calls and not manager.upload_calls
    with sqlite3.connect(source) as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0]==2


def test_worker_noops_when_source_has_no_events(tmp_path):
    worker,manager,source=make_worker(tmp_path,count=0)
    assert asyncio.run(worker.run_once()) is None
    assert not manager.create_calls and not manager.upload_calls