"""Public, read-only Ramzinex market catalogue and ticker adapter.

Ramzinex pairs expose 24h OHLC-like summary fields, but this adapter deliberately
claims no historical OHLCV capability until a candle endpoint is independently
verified. No private API or order method is implemented.
"""
from __future__ import annotations
import json
from decimal import Decimal, InvalidOperation
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from typing import Any
from atlas.market_data.base import MarketDataProvider, ProviderCapabilities


class RamzinexMarketDataError(RuntimeError): pass

class RamzinexMarketDataProvider(MarketDataProvider):
    name='ramzinex'
    def __init__(self,timeout_seconds=8,base_url='https://publicapi.ramzinex.com'):
        if timeout_seconds<=0: raise ValueError('timeout_seconds must be positive')
        self.timeout_seconds=timeout_seconds;self.base_url=base_url.rstrip('/')
    def capabilities(self): return ProviderCapabilities(spot_ticker=True,order_book=True)
    def _get_json(self,path):
        req=Request(self.base_url+path,headers={'User-Agent':'AtlasTradingAI-Research/1.0','Accept':'application/json'})
        try:
            with urlopen(req,timeout=self.timeout_seconds) as resp: payload=json.loads(resp.read().decode('utf-8'))
        except (HTTPError,URLError,TimeoutError,OSError,UnicodeDecodeError,json.JSONDecodeError) as e:
            raise RamzinexMarketDataError(f'Ramzinex public API failed: {type(e).__name__}') from e
        if not isinstance(payload,dict) or not isinstance(payload.get('data'),list):
            raise RamzinexMarketDataError('Malformed Ramzinex pairs response')
        return payload['data']
    @staticmethod
    def _num(v,field,allow_zero=False):
        try:x=Decimal(str(v))
        except (InvalidOperation,TypeError,ValueError) as e: raise RamzinexMarketDataError(f'Invalid {field}') from e
        if not x.is_finite() or (x<0 if allow_zero else x<=0): raise RamzinexMarketDataError(f'Invalid {field}')
        return x
    def fetch_market_pairs(self):
        rows=self._get_json('/exchange/api/v1.0/exchange/pairs')
        if not isinstance(rows,list): raise RamzinexMarketDataError('Ramzinex pairs payload must be an array')
        out=[]
        for p in rows:
            if not isinstance(p,dict) or p.get('is_delist') or p.get('is_temporarily_suspended'): continue
            base=(p.get('base_currency_symbol') or {}).get('en');quote=(p.get('quote_currency_symbol') or {}).get('en')
            if not isinstance(base,str) or not isinstance(quote,str):continue
            base=base.strip().upper();quote=quote.strip().upper()
            if not base or not quote:continue
            fin=(p.get('financial') or {}).get('last24h') or {}
            try:
                last=self._num(fin.get('close') or p.get('sell'),'last price')
                bid=self._num(p.get('buy'),'bid');ask=self._num(p.get('sell'),'ask')
                vol=self._num(fin.get('base_volume',0),'base volume',allow_zero=True)
                quotevol=self._num(fin.get('quote_volume',0),'quote volume',allow_zero=True)
                change=Decimal(str(fin.get('change_percent',0)))
                if not change.is_finite() or bid>ask:continue
            except (RamzinexMarketDataError,InvalidOperation,TypeError,ValueError):continue
            out.append({'exchange':self.name,'pair_id':p.get('pair_id'),'symbol':f'{base}/{quote}',
                'normalized_symbol':f'{base}{quote}','base':base,'quote':quote,'quote_unit':quote,
                'last':float(last),'bid':float(bid),'ask':float(ask),'spread_abs':float(ask-bid),
                'spread_pct':float((ask-bid)/last*100),'change_24h_pct':float(change),
                'base_volume_24h':float(vol),'quote_volume_24h':float(quotevol),
                'open_24h':float(fin.get('open')) if fin.get('open') is not None else None,
                'high_24h':float(fin.get('highest')) if fin.get('highest') is not None else None,
                'low_24h':float(fin.get('lowest')) if fin.get('lowest') is not None else None,
                'is_delisted':False,'is_suspended':False,'source':'ramzinex_public_pairs'})
        return out
    def fetch_available_symbols(self): return [r['normalized_symbol'] for r in self.fetch_market_pairs()]
    def health(self):
        try:return {'provider':self.name,'status':'online','market_type':'spot','pairs_count':len(self.fetch_market_pairs())}
        except RamzinexMarketDataError as e:return {'provider':self.name,'status':'unavailable','market_type':'spot','detail':str(e)}
    def fetch_ohlcv(self,symbol,timeframe,limit=200):
        raise NotImplementedError('Ramzinex historical OHLCV endpoint is not verified; ticker-only capability intentionally advertised')
