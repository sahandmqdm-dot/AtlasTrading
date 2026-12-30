from __future__ import annotations
import argparse, asyncio, json, logging, sqlite3, time, signal
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import URLError
from .domain import MarketEvent, MarketType, EventKind, utc_now, decimal_string
from .storage import EventStore

LOG = logging.getLogger('atlas_edge.candle_collector')
INTERVAL_MS = 60_000
VENUES = ('gate', 'bitget', 'mexc', 'kucoin')

def _get_json(url: str) -> dict | list:
    req = Request(url, headers={'User-Agent':'AtlasEdgePublicCollector/1.0','Accept':'application/json'})
    try:
        with urlopen(req, timeout=12) as response:
            return json.loads(response.read(2_000_000))
    except URLError as exc:
        reason = getattr(exc, 'reason', exc)
        if isinstance(reason, TimeoutError) or 'timed out' in str(reason).lower():
            raise TimeoutError(str(reason)) from exc
        raise

def _closed(open_ms: int, now_ms: int) -> bool:
    return open_ms + INTERVAL_MS <= now_ms - 1_500

def _candle(open_ms, o, h, l, c, volume_base=None, volume_contracts=None, turnover_quote=None):
    values = {'open_time_ms': int(open_ms), 'close_time_ms': int(open_ms) + INTERVAL_MS - 1,
              'interval': '1m', 'open': decimal_string(o), 'high': decimal_string(h),
              'low': decimal_string(l), 'close': decimal_string(c), 'is_closed': True}
    if volume_base is not None: values['volume_base'] = decimal_string(volume_base)
    if volume_contracts is not None: values['volume_contracts'] = decimal_string(volume_contracts)
    if turnover_quote is not None: values['turnover_quote'] = decimal_string(turnover_quote)
    return values

def parse_gate(data, now_ms):
    out=[]
    for r in data if isinstance(data,list) else []:
        if not isinstance(r,dict): continue
        t=int(r.get('t',0))*1000
        if t and _closed(t,now_ms): out.append(_candle(t,r['o'],r['h'],r['l'],r['c'],volume_contracts=r.get('v'),turnover_quote=r.get('sum')))
    return sorted(out,key=lambda x:x['open_time_ms'])[-1:]

def parse_bitget(data, now_ms):
    out=[]
    for r in data if isinstance(data,list) else []:
        if not isinstance(r,(list,tuple)) or len(r)<7: continue
        t=int(r[0]);
        if _closed(t,now_ms): out.append(_candle(t,r[1],r[2],r[3],r[4],volume_base=r[5],turnover_quote=r[6]))
    return sorted(out,key=lambda x:x['open_time_ms'])[-1:]

def parse_mexc(data, now_ms):
    out=[]
    if not isinstance(data,dict): return out
    keys=('time','open','high','low','close','vol','amount')
    if not all(isinstance(data.get(k),list) for k in keys): return out
    for i,t0 in enumerate(data['time']):
        t=int(t0)*1000
        if _closed(t,now_ms): out.append(_candle(t,data['open'][i],data['high'][i],data['low'][i],data['close'][i],volume_contracts=data['vol'][i],turnover_quote=data['amount'][i]))
    return sorted(out,key=lambda x:x['open_time_ms'])[-1:]

def parse_kucoin(data, now_ms):
    out=[]
    for r in data if isinstance(data,list) else []:
        if not isinstance(r,(list,tuple)) or len(r)<7: continue
        t=int(r[0])
        if _closed(t,now_ms): out.append(_candle(t,r[1],r[2],r[3],r[4],volume_contracts=r[5],turnover_quote=r[6]))
    return sorted(out,key=lambda x:x['open_time_ms'])[-1:]

class CandleCollector:
    def __init__(self, catalog, database, limit_per_venue=1, interval_seconds=60, concurrency=4):
        self.catalog=catalog; self.store=EventStore(database); self.limit=int(limit_per_venue)
        self.interval_seconds=max(30,int(interval_seconds)); self.semaphore=asyncio.Semaphore(max(1,int(concurrency)))
        self._venue_locks={v:asyncio.Lock() for v in VENUES}; self._last_request={v:0.0 for v in VENUES}
        self.stop=asyncio.Event()
        self.stats={'requests':0,'retries':0,'events_inserted':0,'duplicates':0,'empty':0,'errors':0}

    def load_symbols(self):
        db=sqlite3.connect(f'file:{self.catalog}?mode=ro',uri=True,timeout=10)
        try:
            rows=db.execute("select exchange,symbol from instruments where active=1 order by exchange,symbol").fetchall()
        finally: db.close()
        grouped={v:[] for v in VENUES}
        for venue,symbol in rows:
            if venue in grouped: grouped[venue].append(symbol)
        if self.limit>0: grouped={v:s[:self.limit] for v,s in grouped.items()}
        return grouped

    def build_url(self, venue, symbol, now_s):
        if venue=='gate': return 'https://api.gateio.ws/api/v4/futures/usdt/candlesticks?'+urlencode({'contract':symbol,'interval':'1m','limit':3})
        if venue=='bitget': return 'https://api.bitget.com/api/v2/mix/market/candles?'+urlencode({'symbol':symbol,'productType':'USDT-FUTURES','granularity':'1m','limit':3})
        if venue=='mexc': return f'https://contract.mexc.com/api/v1/contract/kline/{symbol}?'+urlencode({'interval':'Min1','start':now_s-240,'end':now_s})
        if venue=='kucoin': return 'https://api-futures.kucoin.com/api/v1/kline/query?'+urlencode({'symbol':symbol,'granularity':1,'from':(now_s-240)*1000,'to':now_s*1000})
        raise ValueError('unsupported_venue')

    async def fetch_one(self, venue, symbol):
        async with self.semaphore:
            async with self._venue_locks[venue]:
                delay=0.5-(time.monotonic()-self._last_request[venue])
                if delay>0: await asyncio.sleep(delay)
                self._last_request[venue]=time.monotonic()
            now_s=int(time.time()); url=self.build_url(venue,symbol,now_s)
            try:
                attempts = 3 if venue == 'mexc' else 1
                request_urls = [url]
                if venue == 'mexc' and url.startswith('https://contract.mexc.com/'):
                    request_urls.append(url.replace('https://contract.mexc.com/', 'https://api.mexc.com/', 1))
                raw = None
                for attempt in range(attempts):
                    request_url = request_urls[attempt % len(request_urls)]
                    self.stats['requests'] += 1
                    try:
                        raw = await asyncio.to_thread(_get_json, request_url)
                        break
                    except TimeoutError:
                        if attempt + 1 >= attempts:
                            raise
                        self.stats['retries'] += 1
                        LOG.warning('candle_fetch_retry venue=%s symbol=%s attempt=%s host=%s',
                                    venue, symbol, attempt + 1, request_url.split('/')[2])
                        await asyncio.sleep(0.5 * (attempt + 1))
                if venue=='gate': data=parse_gate(raw,int(time.time()*1000))
                elif venue=='bitget':
                    if not isinstance(raw,dict) or raw.get('code')!='00000': raise ValueError('bitget_api_error:'+str(raw)[:180])
                    data=parse_bitget(raw.get('data'),int(time.time()*1000))
                elif venue=='mexc':
                    if not isinstance(raw,dict) or raw.get('success') is not True: raise ValueError('mexc_api_error:'+str(raw)[:180])
                    data=parse_mexc(raw.get('data'),int(time.time()*1000))
                else:
                    if not isinstance(raw,dict) or raw.get('code')!='200000': raise ValueError('kucoin_api_error:'+str(raw)[:180])
                    data=parse_kucoin(raw.get('data'),int(time.time()*1000))
                if not data: self.stats['empty']+=1; return []
                received=utc_now(); events=[]
                for candle in data:
                    close_ms=candle['close_time_ms']
                    observed=datetime.fromtimestamp(close_ms/1000,tz=timezone.utc).isoformat(timespec='milliseconds')
                    payload={'schema':'atlas.candle.v1','venue':venue,'symbol':symbol,'market_type':'PERPETUAL',**candle}
                    events.append(MarketEvent.create(venue,symbol,MarketType.PERPETUAL,EventKind.CANDLE,payload,close_ms,
                        source=f'{venue}.rest.public_candles.v1',observed_at=observed,available_at=received,received_at=received))
                results=await asyncio.to_thread(self.store.append_many,events,120_000)
                self.stats['events_inserted']+=sum(1 for r in results if r['accepted'])
                self.stats['duplicates']+=sum(1 for r in results if r['duplicate'])
                return events
            except Exception as exc:
                self.stats['errors']+=1; LOG.warning('candle_fetch_failed venue=%s symbol=%s error=%s',venue,symbol,str(exc)[:240]); return []

    async def run_cycle(self):
        symbols=self.load_symbols(); tasks=[]
        for venue,items in symbols.items():
            tasks.extend(self.fetch_one(venue,symbol) for symbol in items)
        await asyncio.gather(*tasks)
        # Full SQLite quick_check scans the database; never run it on every 1m ingest cycle.
        # Integrity is checked separately during controlled maintenance, not on the hot path.
        summary={'at':utc_now(),'symbols':{v:len(s) for v,s in symbols.items()},**self.stats,'database_integrity':'NOT_CHECKED_ON_INGEST_CYCLE'}
        LOG.info('CANDLE_CYCLE %s',json.dumps(summary,sort_keys=True)); return summary

    async def run(self, once=False):
        while not self.stop.is_set():
            started=time.monotonic(); await self.run_cycle()
            if once: return
            delay=max(1.0,self.interval_seconds-(time.monotonic()-started))
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

def main():
    p=argparse.ArgumentParser(description='Atlas public 1m perpetual candle collector (REST venues)')
    p.add_argument('--catalog',required=True);p.add_argument('--database',required=True)
    p.add_argument('--limit-per-venue',type=int,default=1);p.add_argument('--interval-seconds',type=int,default=60)
    p.add_argument('--concurrency',type=int,default=4);p.add_argument('--once',action='store_true');p.add_argument('--log-level',default='INFO')
    a=p.parse_args()
    logging.basicConfig(level=getattr(logging,a.log_level.upper(),logging.INFO),format='%(asctime)s %(levelname)s %(name)s %(message)s')
    collector=CandleCollector(a.catalog,a.database,a.limit_per_venue,a.interval_seconds,a.concurrency)
    async def serve():
        loop=asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try: loop.add_signal_handler(sig, collector.stop.set)
            except (NotImplementedError, RuntimeError): pass
        await collector.run(a.once)
    try: asyncio.run(serve())
    except KeyboardInterrupt: pass
if __name__=='__main__':main()