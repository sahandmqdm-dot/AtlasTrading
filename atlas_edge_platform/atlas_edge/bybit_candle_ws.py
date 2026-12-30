from __future__ import annotations
import argparse,asyncio,json,logging,sqlite3,time,signal
from datetime import datetime,timezone
from pathlib import Path
import websockets
from .domain import MarketEvent,MarketType,EventKind,utc_now,decimal_string
from .storage import EventStore
LOG=logging.getLogger('atlas_edge.bybit_candle_ws')
URI='wss://stream.bybit.com/v5/public/linear'
class BybitCandleWSCollector:
 def __init__(self,catalog,database,limit_per_venue=1):
  self.catalog=Path(catalog);self.store=EventStore(database);self.limit=max(1,int(limit_per_venue));self.inserted=0;self.duplicates=0;self.rejected=0;self.messages=0;self.stop=asyncio.Event()
 def symbols(self):
  db=sqlite3.connect(f'file:{self.catalog}?mode=ro',uri=True)
  try: rows=db.execute("select symbol from instruments where exchange='bybit' and active=1 order by symbol limit ?",(self.limit,)).fetchall()
  finally:db.close()
  return [r[0] for r in rows]
 def normalize(self,symbol,row,received):
  if not row.get('confirm'):return None
  end_ms=int(row['end']);observed=datetime.fromtimestamp(end_ms/1000,tz=timezone.utc).isoformat(timespec='milliseconds')
  payload={'schema':'atlas.candle.v1','venue':'bybit','symbol':symbol,'market_type':'PERPETUAL','interval':'1m','open_time_ms':int(row['start']),'close_time_ms':end_ms,'open':decimal_string(row['open']),'high':decimal_string(row['high']),'low':decimal_string(row['low']),'close':decimal_string(row['close']),'volume_base':decimal_string(row['volume']),'turnover_quote':decimal_string(row['turnover']),'is_closed':True}
  return MarketEvent.create('bybit',symbol,MarketType.PERPETUAL,EventKind.CANDLE,payload,end_ms,source='bybit.websocket.public_kline.v1',sequence=str(row.get('timestamp') or end_ms),observed_at=observed,available_at=received,received_at=received)
 async def run(self):
  symbols=self.symbols()
  if not symbols:raise RuntimeError('no_active_bybit_symbols')
  topics=[f'kline.1.{s}' for s in symbols]
  backoff=1
  while not self.stop.is_set():
   try:
    async with websockets.connect(URI,open_timeout=10,close_timeout=5,ping_interval=None,max_queue=10000) as ws:
     for i in range(0,len(topics),10):
      await ws.send(json.dumps({'op':'subscribe','args':topics[i:i+10]}))
      await asyncio.sleep(0.1)
     LOG.info('BYBIT_CANDLE_WS_CONNECTED symbols=%s topics=%s',len(symbols),len(topics));backoff=1
     while not self.stop.is_set():
      try: raw=await asyncio.wait_for(ws.recv(),timeout=20)
      except asyncio.TimeoutError:
       await ws.send(json.dumps({'op':'ping'}));continue
      msg=json.loads(raw);self.messages+=1
      if msg.get('op')=='subscribe' and msg.get('success') is False:raise RuntimeError('subscribe_rejected:'+str(msg))
      topic=msg.get('topic','')
      if not topic.startswith('kline.1.') or not isinstance(msg.get('data'),list):continue
      symbol=topic.rsplit('.',1)[-1];received=utc_now();events=[]
      for row in msg['data']:
       event=self.normalize(symbol,row,received)
       if event is not None:events.append(event)
      if events:
       results=await asyncio.to_thread(self.store.append_many,events,120_000)
       self.inserted+=sum(1 for r in results if r['accepted']);self.duplicates+=sum(1 for r in results if r['duplicate']);self.rejected+=sum(1 for r in results if not r['accepted'] and not r['duplicate'])
       LOG.info('BYBIT_CANDLE_BATCH symbols=%s inserted=%s duplicate=%s rejected=%s',len(events),self.inserted,self.duplicates,self.rejected)
   except asyncio.CancelledError:raise
   except Exception as exc:
    LOG.warning('BYBIT_CANDLE_WS_RECONNECT error=%s backoff=%s',str(exc)[:240],backoff)
    await asyncio.sleep(backoff);backoff=min(30,backoff*2)

def main():
 p=argparse.ArgumentParser(description='Atlas Bybit public 1m candle WebSocket collector')
 p.add_argument('--catalog',required=True);p.add_argument('--database',required=True);p.add_argument('--limit-per-venue',type=int,default=1);p.add_argument('--log-level',default='INFO')
 a=p.parse_args();logging.basicConfig(level=getattr(logging,a.log_level.upper(),logging.INFO),format='%(asctime)s %(levelname)s %(name)s %(message)s')
 collector=BybitCandleWSCollector(a.catalog,a.database,a.limit_per_venue)
 async def serve():
  loop=asyncio.get_running_loop()
  for sig in (signal.SIGINT,signal.SIGTERM):
   try:loop.add_signal_handler(sig,collector.stop.set)
   except (NotImplementedError,RuntimeError):pass
  await collector.run()
 try:asyncio.run(serve())
 except KeyboardInterrupt:pass
if __name__=='__main__':main()