import tempfile,unittest
from pathlib import Path
from atlas_edge.config import load_config,ConfigurationError
from atlas_edge.resilience import CircuitBreaker,TokenBucket,bounded_retry
from atlas_edge.storage import EventStore
from atlas_edge.health import build_health
from atlas_edge.domain import MarketEvent,MarketType,EventKind
from atlas_edge.service import IngestionService
class HardeningTests(unittest.TestCase):
 def test_config_safety_gate(self):
  p=Path(__file__).parents[1]/"config/platform.json"
  self.assertFalse(load_config(p)["trading_enabled"])
 def test_config_rejects_live(self):
  import json
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/"c.json"; p.write_text(json.dumps({"schema_version":1,"trading_enabled":True,
    "private_account_api":False,"dry_run":True,"paper_only":True}))
   with self.assertRaises(ConfigurationError): load_config(p)
 def test_breaker_opens(self):
  b=CircuitBreaker(2,30); b.failure(); b.failure()
  self.assertFalse(b.allow())
 def test_token_bucket(self):
  b=TokenBucket(10,1); self.assertTrue(b.acquire()); self.assertFalse(b.acquire())
 def test_retry_success(self):
  calls={"n":0}
  def op():
   calls["n"]+=1
   if calls["n"]<2: raise TimeoutError()
   return "ok"
  self.assertEqual(bounded_retry(op,attempts=2,base_delay=0),"ok")
 def test_rejected_event_is_audited(self):
  with tempfile.TemporaryDirectory() as d:
   store=EventStore(Path(d)/"db.sqlite3")
   e=MarketEvent.create("v","BTC",MarketType.SPOT,EventKind.TICKER,{"p":"1"},None,"test")
   result=IngestionService(store).ingest(e)
   self.assertFalse(result["accepted"])
   with store.connect() as c:
    self.assertEqual(c.execute("select count(*) from quality_issues").fetchone()[0],1)
 def test_health_fails_closed(self):
  with tempfile.TemporaryDirectory() as d:
   store=EventStore(Path(d)/"db.sqlite3")
   report=build_health(store,{"trading_enabled":False,"private_account_api":False})
   self.assertEqual(report.readiness,"NOT_READY")
if __name__=="__main__": unittest.main()