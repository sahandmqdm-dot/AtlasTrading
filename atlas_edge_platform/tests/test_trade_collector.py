from atlas_edge.trade_collector import normalize_trade,TradeBucket,mark_late_trade
from atlas_edge.domain import utc_now
import json

def test_gate_trade_signed_contract_size():
 e=normalize_trade('gate','BTC_USDT',{'id':123,'size':-4,'create_time_ms':1797810217941,'price':'100'},utc_now())
 assert '"side":"sell"' in e.payload_json and '"volume_contracts":"4"' in e.payload_json

def test_bitget_trade_base_volume():
 e=normalize_trade('bitget','BTCUSDT',{'tradeId':'x','ts':'1797810216507','price':'100','size':'0.01','side':'buy'},utc_now())
 assert '"volume_base":"0.01"' in e.payload_json

def test_mexc_trade_side_and_contract_volume():
 e=normalize_trade('mexc','BTC_USDT',{'i':'x','t':1797810217065,'p':'100','v':13,'T':2},utc_now())
 assert '"side":"sell"' in e.payload_json and '"volume_contracts":"13"' in e.payload_json

def test_kucoin_trade_nanoseconds_to_milliseconds():
 e=normalize_trade('kucoin','XBTUSDTM',{'tradeId':'x','ts':1797810216816000000,'price':'100','size':43,'side':'sell'},utc_now())
 assert e.exchange_ts_ms==1797810216816

def test_bybit_trade_base_volume():
 e=normalize_trade('bybit','BTCUSDT',{'i':'x','T':1797810217495,'p':'100','v':'0.006','S':'Buy','BT':False},utc_now())
 assert '"side":"buy"' in e.payload_json and '"volume_base":"0.006"' in e.payload_json

def test_trade_bucket_aggregates_buy_sell_and_vwap():
 b=TradeBucket('gate','ETH_USDT',1797810217000,'contracts')
 for row in [{'id':'1','size':2,'create_time_ms':1797810217100,'price':'10'},{'id':'2','size':-3,'create_time_ms':1797810217900,'price':'11'}]:
  e=normalize_trade('gate','ETH_USDT',row,utc_now());b.add(e)
 event=b.to_event(utc_now());p=json.loads(event.payload_json)
 assert p['trade_count']==2 and p['buy_count']==1 and p['sell_count']==1
 assert p['volume_contracts_buy']=='2' and p['volume_contracts_sell']=='3' and p['vwap_price']=='10.6'
 assert event.kind=='TRADE_AGGREGATE' and event.available_at==event.received_at


def test_trade_bucket_uses_exchange_time_for_first_and_last_price():
 b=TradeBucket('gate','ETH_USDT',1797810217000,'contracts')
 late=normalize_trade('gate','ETH_USDT',{'id':'later','size':1,'create_time_ms':1797810217900,'price':'11'},utc_now())
 early=normalize_trade('gate','ETH_USDT',{'id':'earlier','size':1,'create_time_ms':1797810217100,'price':'10'},utc_now())
 b.add(late);b.add(early)
 p=json.loads(b.to_event(utc_now()).payload_json)
 assert p['first_price']=='10' and p['last_price']=='11'
 assert p['first_trade_ts_ms']==1797810217100 and p['last_trade_ts_ms']==1797810217900


def test_trade_bucket_deduplicates_trade_ids_and_hash_is_order_independent():
 rows=[{'id':'a','size':2,'create_time_ms':1797810217100,'price':'10'},
       {'id':'b','size':3,'create_time_ms':1797810217200,'price':'11'}]
 events=[normalize_trade('gate','ETH_USDT',row,utc_now()) for row in rows]
 first=TradeBucket('gate','ETH_USDT',1797810217000,'contracts')
 second=TradeBucket('gate','ETH_USDT',1797810217000,'contracts')
 assert first.add(events[0]) is True
 assert first.add(events[0]) is False
 first.add(events[1]);second.add(events[1]);second.add(events[0])
 p1=json.loads(first.to_event(utc_now()).payload_json)
 p2=json.loads(second.to_event(utc_now()).payload_json)
 assert p1['trade_count']==2 and p1['trade_ids_sha256']==p2['trade_ids_sha256']


def test_late_trade_is_preserved_with_explicit_pit_marker():
 event=normalize_trade('gate','ETH_USDT',{'id':'late-1','size':1,'create_time_ms':1797810217100,'price':'10'},utc_now())
 late=mark_late_trade(event,1797810217000)
 payload=json.loads(late.payload_json)
 assert late.kind=='TRADE'
 assert payload['late_after_aggregate_flush'] is True
 assert payload['aggregate_window_start_ms']==1797810217000
 assert late.available_at==event.available_at and late.received_at==event.received_at
 assert late.event_id!=event.event_id


def test_enqueue_preserves_late_trade_as_raw_event():
 import asyncio
 from atlas_edge.trade_collector import TradeCollector
 collector=object.__new__(TradeCollector)
 collector.queue=asyncio.Queue(maxsize=4)
 collector.last_flushed={('gate','ETH_USDT'):1797810217000}
 collector.buckets={}
 collector.stats={'raw_received':0,'late_trade_preserved':0,'late_trade_dropped':0,'queue_dropped':0,'raw_duplicates':0,'rejected':0,'invalid_zero_size':0}
 collector.quality=lambda *args,**kwargs:None
 collector.enqueue('gate','ETH_USDT',{'id':'late-path','size':2,'create_time_ms':1797810217100,'price':'10'})
 event=collector.queue.get_nowait()
 payload=json.loads(event.payload_json)
 assert event.kind=='TRADE'
 assert payload['late_after_aggregate_flush'] is True
 assert payload['trade_id']=='late-path'
 assert collector.stats['late_trade_preserved']==1
 assert collector.stats['late_trade_dropped']==0