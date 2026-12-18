from decimal import Decimal
import pytest
from atlas.market_data.ramzinex import RamzinexMarketDataProvider, RamzinexMarketDataError

SAMPLE={'data':[{'pair_id':2,'base_currency_symbol':{'en':'btc','fa':'بیت'},'quote_currency_symbol':{'en':'irr','fa':'ریال'},'buy':'173000000000','sell':'174000000000','is_delist':0,'is_temporarily_suspended':0,'financial':{'last24h':{'close':'174000000000','base_volume':'2.5','quote_volume':'400000000000','change_percent':'-1.2','open':'176000000000','highest':'180000000000','lowest':'170000000000'}}},{'pair_id':4,'base_currency_symbol':{'en':'usdt'},'quote_currency_symbol':{'en':'irr'},'buy':'900000','sell':'910000','is_delist':1,'financial':{'last24h':{}}}]}
class MockProvider(RamzinexMarketDataProvider):
 def _get_json(self,path): assert path.endswith('/pairs');return SAMPLE['data']

def test_pair_parse_quote_unit_and_delist_filter():
 rows=MockProvider().fetch_market_pairs();assert len(rows)==1
 r=rows[0];assert r['symbol']=='BTC/IRR' and r['normalized_symbol']=='BTCIRR'
 assert r['quote_unit']=='IRR' and r['last']==174000000000 and r['spread_pct']>0
 assert r['change_24h_pct']==-1.2 and r['base_volume_24h']==2.5

def test_capabilities_ticker_only():
 p=MockProvider();c=p.capabilities();assert c.spot_ticker and c.order_book and not c.spot_ohlcv
 with pytest.raises(NotImplementedError):p.fetch_ohlcv('BTCIRR','15m')

def test_bad_payload_rejected():
 class Bad(MockProvider):
  def _get_json(self,path):return {'not_data':[]}
 with pytest.raises(RamzinexMarketDataError):Bad().fetch_market_pairs()

def test_bad_price_pair_skipped():
 class BadPrice(MockProvider):
  def _get_json(self,path):return [{'pair_id':1,'base_currency_symbol':{'en':'btc'},'quote_currency_symbol':{'en':'irr'},'buy':'NaN','sell':'10','financial':{'last24h':{}}}]
 assert BadPrice().fetch_market_pairs()==[]
