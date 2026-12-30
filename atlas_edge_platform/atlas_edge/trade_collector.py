from __future__ import annotations
import argparse,asyncio,hashlib,json,logging,signal,sqlite3,time,urllib.request,uuid
from dataclasses import dataclass,field
from datetime import datetime,timezone
from decimal import Decimal
from pathlib import Path
import websockets
from .domain import MarketEvent,MarketType,EventKind,utc_now,decimal_string
from .storage import EventStore
LOG=logging.getLogger('atlas_edge.trade_collector')
WS={'gate':'wss://fx-ws.gateio.ws/v4/ws/usdt','bitget':'wss://ws.bitget.com/v2/ws/public','mexc':'wss://contract.mexc.com/edge','bybit':'wss://stream.bybit.com/v5/public/linear'}

def _ts(value,unit='ms'):
 n=int(value)
 if unit=='ns':n//=1_000_000
 elif unit=='s':n*=1000
 return n

def normalize_trade(venue,symbol,row,received):
 if venue=='gate':
  signed=int(row['size']);side='buy' if signed>0 else 'sell';size=abs(signed);ts=_ts(row.get('create_time_ms') or row.get('create_time'),'ms' if row.get('create_time_ms') else 's');tid=str(row['id']);qty={'volume_contracts':decimal_string(size)};price=row.get('price')
 elif venue=='bitget':
  side=str(row['side']).lower();size=decimal_string(row['size']);ts=_ts(row['ts']);tid=str(row.get('tradeId') or row.get('i'));qty={'volume_base':size};price=row.get('price')
 elif venue=='mexc':
  side='buy' if int(row['T'])==1 else 'sell' if int(row['T'])==2 else None
  if side is None:raise ValueError('invalid_mexc_trade_side')
  size=decimal_string(row['v']);ts=_ts(row['t']);tid=str(row.get('i'));qty={'volume_contracts':size};price=row.get('p')
 elif venue=='kucoin':
  side=str(row['side']).lower();size=decimal_string(row['size']);ts=_ts(row['ts'],'ns');tid=str(row.get('tradeId') or row.get('sequence'));qty={'volume_contracts':size};price=row.get('price')
 elif venue=='bybit':
  side=str(row['S']).lower();size=decimal_string(row['v']);ts=_ts(row['T']);tid=str(row['i']);qty={'volume_base':size};price=row.get('p')
 else:raise ValueError('unsupported_trade_venue')
 if side not in ('buy','sell'):raise ValueError('invalid_trade_side')
 price=decimal_string(price)
 if Decimal(size)==0 or Decimal(price)<=0:raise ValueError('zero_trade_value')
 observed=datetime.fromtimestamp(ts/1000,tz=timezone.utc).isoformat(timespec='milliseconds')
 payload={'schema':'atlas.trade.v1','venue':venue,'symbol':symbol,'market_type':'PERPETUAL','trade_id':tid,'side':side,'price':price,**qty}
 if venue=='bybit':payload.update({'is_block_trade':bool(row.get('BT',False)),'is_rpi':bool(row.get('RPI',False))})
 if venue=='mexc':payload.update({'open_close_flag':row.get('O'),'self_trade_flag':row.get('M')})
 return MarketEvent.create(venue,symbol,MarketType.PERPETUAL,EventKind.TRADE,payload,ts,source=f'{venue}.websocket.public_trades.v1',sequence=tid,observed_at=observed,available_at=received,received_at=received)

def mark_late_trade(event, window_start_ms):
 payload=json.loads(event.payload_json)
 payload['late_after_aggregate_flush']=True
 payload['aggregate_window_start_ms']=int(window_start_ms)
 return MarketEvent.create(
  event.venue,event.symbol,MarketType.PERPETUAL,EventKind.TRADE,payload,
  event.exchange_ts_ms,source=event.source,sequence=event.sequence,
  observed_at=event.observed_at,available_at=event.available_at,
  received_at=event.received_at,
 )

@dataclass
class TradeBucket:
 venue:str;symbol:str;window_start_ms:int;unit:str
 trade_count:int=0;buy_count:int=0;sell_count:int=0
 buy_volume:Decimal=field(default_factory=lambda:Decimal('0'))
 sell_volume:Decimal=field(default_factory=lambda:Decimal('0'))
 weighted_price_sum:Decimal=field(default_factory=lambda:Decimal('0'))
 total_volume:Decimal=field(default_factory=lambda:Decimal('0'))
 buy_quote:Decimal=field(default_factory=lambda:Decimal('0'))
 sell_quote:Decimal=field(default_factory=lambda:Decimal('0'))
 first_price:Decimal|None=None;last_price:Decimal|None=None;high:Decimal|None=None;low:Decimal|None=None
 first_ts_ms:int|None=None;last_ts_ms:int|None=None
 first_trade_id:str|None=None;last_trade_id:str|None=None
 trade_ids:set[str]=field(default_factory=set)
 def add(self,event):
  p=json.loads(event.payload_json);price=Decimal(p['price']);side=p['side'];qty=Decimal(p.get('volume_base',p.get('volume_contracts','0')));trade_id=str(p['trade_id'])
  if trade_id in self.trade_ids:return False
  self.trade_ids.add(trade_id)
  if p.get('volume_base') is not None:self.unit='base'
  self.trade_count+=1;self.buy_count+=side=='buy';self.sell_count+=side=='sell'
  if side=='buy':self.buy_volume+=qty
  else:self.sell_volume+=qty
  self.total_volume+=qty;self.weighted_price_sum+=price*qty
  if self.unit=='base':
   if side=='buy':self.buy_quote+=price*qty
   else:self.sell_quote+=price*qty
  key=(int(event.exchange_ts_ms),trade_id)
  first_key=(self.first_ts_ms,self.first_trade_id) if self.first_ts_ms is not None else None
  last_key=(self.last_ts_ms,self.last_trade_id) if self.last_ts_ms is not None else None
  if first_key is None or key<first_key:
   self.first_ts_ms,self.first_trade_id,self.first_price=key[0],key[1],price
  if last_key is None or key>=last_key:
   self.last_ts_ms,self.last_trade_id,self.last_price=key[0],key[1],price
  self.high=price if self.high is None or price>self.high else self.high
  self.low=price if self.low is None or price<self.low else self.low
  return True
 def to_event(self,received):
  digest_obj=hashlib.sha256()
  for trade_id in sorted(self.trade_ids):digest_obj.update((trade_id+'\n').encode())
  digest=digest_obj.hexdigest();vwap=self.weighted_price_sum/self.total_volume if self.total_volume else Decimal('0')
  payload={'schema':'atlas.trade_aggregate.v1','venue':self.venue,'symbol':self.symbol,'market_type':'PERPETUAL','interval_ms':1000,'window_start_ms':self.window_start_ms,'window_end_ms':self.window_start_ms+999,'trade_count':self.trade_count,'buy_count':self.buy_count,'sell_count':self.sell_count,'first_trade_ts_ms':self.first_ts_ms,'last_trade_ts_ms':self.last_ts_ms,'first_price':decimal_string(self.first_price),'last_price':decimal_string(self.last_price),'high':decimal_string(self.high),'low':decimal_string(self.low),'vwap_price':decimal_string(vwap),'trade_ids_sha256':digest,'volume_unit':self.unit}
  if self.unit=='base':payload.update({'volume_base_buy':decimal_string(self.buy_volume),'volume_base_sell':decimal_string(self.sell_volume),'turnover_quote_buy':decimal_string(self.buy_quote),'turnover_quote_sell':decimal_string(self.sell_quote)})
  else:payload.update({'volume_contracts_buy':decimal_string(self.buy_volume),'volume_contracts_sell':decimal_string(self.sell_volume)})
  observed=datetime.fromtimestamp(self.last_ts_ms/1000,tz=timezone.utc).isoformat(timespec='milliseconds')
  return MarketEvent.create(self.venue,self.symbol,MarketType.PERPETUAL,EventKind.TRADE_AGGREGATE,payload,self.last_ts_ms,source=f'{self.venue}.websocket.public_trades.aggregate_1s.v1',sequence=digest,observed_at=observed,available_at=received,received_at=received)

class TradeCollector:
 def __init__(self,catalog,database,limit_per_venue=1,queue_size=20000,batch_size=250):
  self.catalog=Path(catalog);self.store=EventStore(database);self.limit=max(1,int(limit_per_venue));self.queue=asyncio.Queue(maxsize=max(1000,int(queue_size)));self.batch_size=max(1,int(batch_size));self.stop=asyncio.Event();self.buckets={};self.last_flushed={};self.quality_last={};self.stats={'raw_received':0,'aggregates_created':0,'inserted':0,'duplicates':0,'rejected':0,'invalid_zero_size':0,'late_trade_preserved':0,'late_trade_dropped':0,'raw_duplicates':0,'queue_dropped':0,'reconnects':0};self._last_stats_log=time.monotonic()
 def symbols(self):
  db=sqlite3.connect(f'file:{self.catalog}?mode=ro',uri=True)
  try:rows=db.execute("select i.exchange,i.symbol from instruments i join health_selection h on h.venue=i.exchange and h.symbol=i.symbol and h.selected=1 and h.status='ACTIVE' left join universe_selection u on u.venue=i.exchange and u.symbol=i.symbol where i.active=1 order by i.exchange,coalesce(u.liquidity_rank,999999),i.symbol").fetchall()
  finally:db.close()
  out={v:[] for v in ('gate','bitget','bybit','mexc','kucoin')}
  for v,s in rows:
   if v in out and len(out[v])<self.limit:out[v].append(s)
  return out
 def quality(self,venue,symbol,code,details):
  key=(venue,symbol,code);now=time.monotonic()
  if now-self.quality_last.get(key,0)>=60:
   self.quality_last[key]=now
   asyncio.create_task(asyncio.to_thread(self.store.record_quality,None,[code],{'venue':venue,'symbol':symbol,**details}))
 def enqueue(self,venue,symbol,row):
  try:
   event=normalize_trade(venue,symbol,row,utc_now());p=json.loads(event.payload_json);self.stats['raw_received']+=1
   sec=(event.exchange_ts_ms//1000)*1000;key=(venue,symbol,sec);last=self.last_flushed.get((venue,symbol),-1)
   if sec<=last:
    late_event=mark_late_trade(event,sec)
    try:
     self.queue.put_nowait(late_event)
     self.stats['late_trade_preserved']+=1
     self.quality(venue,symbol,'LATE_TRADE_AFTER_AGGREGATE_FLUSH',{'trade_id':p['trade_id'],'preserved_as_raw_trade':True})
    except asyncio.QueueFull:
     self.stats['late_trade_dropped']+=1;self.stats['queue_dropped']+=1
     self.quality(venue,symbol,'LATE_TRADE_QUEUE_OVERFLOW',{'trade_id':p['trade_id']})
    return
   unit='base' if p.get('volume_base') is not None else 'contracts'
   bucket=self.buckets.get(key)
   if bucket is None:bucket=TradeBucket(venue,symbol,sec,unit);self.buckets[key]=bucket
   if not bucket.add(event):self.stats['raw_duplicates']+=1
  except Exception as exc:
   if 'zero_trade_value' in str(exc):self.stats['invalid_zero_size']+=1;self.quality(venue,symbol,'ZERO_SIZE_TRADE_IGNORED',{'reason':str(exc)[:120]})
   else:self.stats['rejected']+=1;self.quality(venue,symbol,'TRADE_NORMALIZATION_REJECTED',{'reason':str(exc)[:160]})
 async def flusher(self):
  while not self.stop.is_set():
   now_ms=int(time.time()*1000);cutoff=now_ms-2000;ready=[k for k in self.buckets if k[2]+999<=cutoff]
   if ready:
    events=[];received=utc_now()
    for key in sorted(ready,key=lambda x:(x[0],x[1],x[2])):
     bucket=self.buckets.pop(key);self.last_flushed[(bucket.venue,bucket.symbol)]=max(self.last_flushed.get((bucket.venue,bucket.symbol),-1),bucket.window_start_ms);events.append(bucket.to_event(received))
    for event in events:
     try:self.queue.put_nowait(event);self.stats['aggregates_created']+=1
     except asyncio.QueueFull:self.stats['queue_dropped']+=1;self.quality(event.venue,event.symbol,'TRADE_AGGREGATE_QUEUE_OVERFLOW',{'window_start_ms':event.exchange_ts_ms//1000*1000})
   if time.monotonic()-self._last_stats_log>=30:
    LOG.info('TRADE_AGGREGATE_STATS %s buckets=%s queue=%s',json.dumps(self.stats,sort_keys=True),len(self.buckets),self.queue.qsize());self._last_stats_log=time.monotonic()
   await asyncio.sleep(.25)
  # Final flush on graceful shutdown.
  if self.buckets:
   received=utc_now()
   for key,bucket in sorted(self.buckets.items(),key=lambda x:x[0][2]):
    try:self.queue.put_nowait(bucket.to_event(received));self.stats['aggregates_created']+=1
    except asyncio.QueueFull:self.stats['queue_dropped']+=1
   self.buckets.clear()
 async def writer(self):
  while True:
   batch=[]
   try:batch.append(await asyncio.wait_for(self.queue.get(),timeout=.2))
   except asyncio.TimeoutError:pass
   while len(batch)<self.batch_size:
    try:batch.append(self.queue.get_nowait())
    except asyncio.QueueEmpty:break
   if batch:
    try:
     results=await asyncio.to_thread(self.store.append_many,batch,30_000)
     self.stats['inserted']+=sum(1 for r in results if r['accepted']);self.stats['duplicates']+=sum(1 for r in results if r['duplicate']);self.stats['rejected']+=sum(1 for r in results if not r['accepted'] and not r['duplicate'])
    except Exception as exc:LOG.exception('trade_aggregate_batch_write_failed count=%s error=%s',len(batch),exc);self.stats['rejected']+=len(batch)
    finally:
     for _ in batch:self.queue.task_done()
 async def kucoin_uri(self):
  def fetch():
   req=urllib.request.Request('https://api-futures.kucoin.com/api/v1/bullet-public',data=b'',method='POST',headers={'User-Agent':'AtlasEdgePublicCollector/1.0'})
   with urllib.request.urlopen(req,timeout=8) as r:return json.loads(r.read())
  raw=await asyncio.to_thread(fetch)
  if raw.get('code')!='200000':raise RuntimeError('kucoin_public_token_failed')
  d=raw['data'];return d['instanceServers'][0]['endpoint']+'?token='+d['token']+'&connectId=atlas-trades-'+uuid.uuid4().hex
 async def heartbeat(self,ws,venue):
  interval={'mexc':12,'kucoin':15,'bitget':20,'bybit':20,'gate':20}[venue]
  while True:
   await asyncio.sleep(interval)
   if venue=='bitget':await ws.send('ping')
   elif venue=='mexc':await ws.send(json.dumps({'method':'ping'}))
   elif venue=='kucoin':await ws.send(json.dumps({'id':str(int(time.time()*1000)),'type':'ping'}))
   elif venue=='bybit':await ws.send(json.dumps({'op':'ping'}))
   else:
    await ws.send(json.dumps({'time':int(time.time()),'channel':'futures.ping'}))
 async def session(self,venue,symbols):
  backoff=1
  while not self.stop.is_set():
   heartbeat_task=None
   try:
    uri=await self.kucoin_uri() if venue=='kucoin' else WS[venue]
    async with websockets.connect(uri,open_timeout=10,close_timeout=5,ping_interval=None,max_queue=20000) as ws:
     if venue=='gate':await ws.send(json.dumps({'time':int(time.time()),'channel':'futures.trades','event':'subscribe','payload':symbols}))
     elif venue=='bitget':await ws.send(json.dumps({'op':'subscribe','args':[{'instType':'USDT-FUTURES','channel':'trade','instId':s} for s in symbols]}))
     elif venue=='mexc':
      for s in symbols:await ws.send(json.dumps({'method':'sub.deal','param':{'symbol':s,'compress':False}}));await asyncio.sleep(.05)
     elif venue=='kucoin':
      for s in symbols:await ws.send(json.dumps({'id':int(time.time()*1000),'type':'subscribe','topic':'/contractMarket/execution:'+s,'privateChannel':False,'response':True}));await asyncio.sleep(.05)
     else:await ws.send(json.dumps({'op':'subscribe','args':['publicTrade.'+s for s in symbols]}))
     LOG.info('TRADE_WS_CONNECTED venue=%s symbols=%s',venue,len(symbols));backoff=1
     heartbeat_task=asyncio.create_task(self.heartbeat(ws,venue))
     while not self.stop.is_set():
      raw=await asyncio.wait_for(ws.recv(),timeout=40)
      if heartbeat_task.done():await heartbeat_task
      if isinstance(raw,bytes):raw=raw.decode('utf-8','replace')
      if raw in ('pong','ping'):continue
      msg=json.loads(raw)
      if venue=='gate' and msg.get('channel')=='futures.trades' and msg.get('event')=='update':
       for row in msg.get('result',[]):
        s=row.get('contract')
        if s in symbols:self.enqueue(venue,s,row)
      elif venue=='bitget' and msg.get('arg',{}).get('channel')=='trade':
       s=msg.get('arg',{}).get('instId')
       for row in msg.get('data',[]):self.enqueue(venue,s,row)
      elif venue=='mexc' and msg.get('channel')=='push.deal':
       s=msg.get('symbol')
       if s in symbols:
        rows=msg.get('data',[]);rows=rows if isinstance(rows,list) else [rows]
        for row in rows:self.enqueue(venue,s,row)
      elif venue=='kucoin' and msg.get('topic','').startswith('/contractMarket/execution:') and msg.get('type')=='message':
       row=msg.get('data',{});s=row.get('symbol')
       if s in symbols:self.enqueue(venue,s,row)
      elif venue=='bybit' and msg.get('topic','').startswith('publicTrade.'):
       for row in msg.get('data',[]):self.enqueue(venue,row.get('s'),row)
   except asyncio.CancelledError:raise
   except Exception as exc:
    self.stats['reconnects']+=1;LOG.warning('TRADE_WS_RECONNECT venue=%s error=%s backoff=%s',venue,str(exc)[:220],backoff);await asyncio.sleep(backoff);backoff=min(30,backoff*2)
   finally:
    if heartbeat_task is not None:
     heartbeat_task.cancel();await asyncio.gather(heartbeat_task,return_exceptions=True)
 async def run(self):
  symbols=self.symbols();LOG.info('TRADE_UNIVERSE %s',json.dumps({v:len(s) for v,s in symbols.items()},sort_keys=True))
  writer=asyncio.create_task(self.writer());flusher=asyncio.create_task(self.flusher())
  sessions=[asyncio.create_task(self.session(v,s)) for v,s in symbols.items() if s]
  try:await self.stop.wait()
  finally:
   for task in sessions:task.cancel()
   await asyncio.gather(*sessions,return_exceptions=True)
   await flusher
   await self.queue.join()
   writer.cancel();await asyncio.gather(writer,return_exceptions=True)
   LOG.info('TRADE_COLLECTOR_STOPPED %s',json.dumps(self.stats,sort_keys=True))

def main():
 p=argparse.ArgumentParser(description='Atlas public perpetual trade-flow collector; persists 1s aggregates to control disk growth')
 p.add_argument('--catalog',required=True);p.add_argument('--database',required=True);p.add_argument('--limit-per-venue',type=int,default=1);p.add_argument('--queue-size',type=int,default=20000);p.add_argument('--batch-size',type=int,default=250);p.add_argument('--log-level',default='INFO')
 a=p.parse_args();logging.basicConfig(level=getattr(logging,a.log_level.upper(),logging.INFO),format='%(asctime)s %(levelname)s %(name)s %(message)s')
 collector=TradeCollector(a.catalog,a.database,a.limit_per_venue,a.queue_size,a.batch_size)
 async def runner():
  loop=asyncio.get_running_loop()
  for sig in (signal.SIGINT,signal.SIGTERM):
   try:loop.add_signal_handler(sig,collector.stop.set)
   except (NotImplementedError,RuntimeError):pass
  await collector.run()
 try:asyncio.run(runner())
 except KeyboardInterrupt:pass
if __name__=='__main__':main()