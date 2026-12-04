"""Read-only Ramzinex spot market data. Leveraged account APIs are deliberately separate."""
from __future__ import annotations
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from atlas.market_data.base import MarketDataProvider, ProviderCapabilities

class RamzinexMarketDataError(RuntimeError):
    pass

class RamzinexMarketDataProvider(MarketDataProvider):
    name = "ramzinex"
    def __init__(self, timeout_seconds: float = 8, base_url: str = "https://publicapi.ramzinex.com"):
        if timeout_seconds <= 0: raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds, self.base_url = timeout_seconds, base_url.rstrip("/")
    def capabilities(self): return ProviderCapabilities(spot_ticker=True, order_book=True)
    def _get_json(self, path):
        req = Request(self.base_url + path, headers={"User-Agent":"AtlasTradingAI-Research/1.0","Accept":"application/json"})
        try:
            with urlopen(req, timeout=self.timeout_seconds) as resp: payload=json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RamzinexMarketDataError(f"Ramzinex public API failed: {type(exc).__name__}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), (list, dict)):
            raise RamzinexMarketDataError("Malformed Ramzinex response")
        return payload["data"]
    @staticmethod
    def _num(v, field, allow_zero=False):
        try: x=Decimal(str(v))
        except (InvalidOperation,TypeError,ValueError) as exc: raise RamzinexMarketDataError(f"Invalid {field}") from exc
        if not x.is_finite() or (x < 0 if allow_zero else x <= 0): raise RamzinexMarketDataError(f"Invalid {field}")
        return x
    def fetch_market_pairs(self):
        rows=self._get_json("/exchange/api/v1.0/exchange/pairs")
        if not isinstance(rows,list): raise RamzinexMarketDataError("Pairs payload must be an array")
        out=[]
        for p in rows:
            if not isinstance(p,dict) or p.get("is_delist") or p.get("is_temporarily_suspended"): continue
            base=(p.get("base_currency_symbol") or {}).get("en"); quote=(p.get("quote_currency_symbol") or {}).get("en")
            if not isinstance(base,str) or not isinstance(quote,str): continue
            base,quote=base.strip().upper(),quote.strip().upper()
            if not base or not quote: continue
            fin=(p.get("financial") or {}).get("last24h") or {}
            try:
                last=self._num(fin.get("close") or p.get("sell"),"last"); bid=self._num(p.get("buy"),"bid"); ask=self._num(p.get("sell"),"ask")
                vol=self._num(fin.get("base_volume",0),"base volume",True); qvol=self._num(fin.get("quote_volume",0),"quote volume",True)
                change=Decimal(str(fin.get("change_percent",0)))
                if not change.is_finite() or bid>ask: continue
            except (RamzinexMarketDataError,InvalidOperation,TypeError,ValueError): continue
            out.append({"exchange":self.name,"pair_id":p.get("pair_id"),"symbol":f"{base}/{quote}","normalized_symbol":f"{base}{quote}","base":base,"quote":quote,"quote_unit":quote,
                "last":float(last),"bid":float(bid),"ask":float(ask),"spread_abs":float(ask-bid),"spread_pct":float((ask-bid)/last*100),
                "change_24h_pct":float(change),"base_volume_24h":float(vol),"quote_volume_24h":float(qvol),
                "open_24h":float(fin["open"]) if fin.get("open") is not None else None,"high_24h":float(fin["highest"]) if fin.get("highest") is not None else None,
                "low_24h":float(fin["lowest"]) if fin.get("lowest") is not None else None,"is_delisted":False,"is_suspended":False,"source":"ramzinex_public_pairs"})
        return out
    def fetch_available_symbols(self): return [r["normalized_symbol"] for r in self.fetch_market_pairs()]
    def fetch_order_book(self, pair_id: int, *, depth: int = 50):
        if isinstance(pair_id,bool) or not isinstance(pair_id,int) or pair_id<=0: raise ValueError("pair_id must be a positive integer")
        if isinstance(depth,bool) or not isinstance(depth,int) or not 1<=depth<=50: raise ValueError("depth must be 1..50")
        raw=self._get_json(f"/exchange/api/v1.0/exchange/orderbooks/{pair_id}/buys_sells")
        if not isinstance(raw,dict) or not isinstance(raw.get("buys"),list) or not isinstance(raw.get("sells"),list): raise RamzinexMarketDataError("Malformed order book")
        def levels(side):
            result=[]
            # Parse the full returned side before sorting: some Ramzinex responses
            # are reverse-ordered, so slicing first can discard the best levels.
            for row in side:
                if not isinstance(row,list) or len(row)<2: raise RamzinexMarketDataError("Malformed order-book level")
                price=self._num(row[0],"level price"); amount=self._num(row[1],"level amount")
                ts=int(row[6]) if len(row)>6 and row[6] is not None else None
                result.append({"price":float(price),"amount":float(amount),"timestamp_ms":ts})
            return result
        # Ramzinex does not guarantee that the REST arrays are ordered best-first.
        # Sort locally before deriving top-of-book, VWAP, spread or shadow fills.
        bids=sorted(levels(raw["buys"]),key=lambda level:level["price"],reverse=True)
        asks=sorted(levels(raw["sells"]),key=lambda level:level["price"])
        bids=bids[:depth]
        asks=asks[:depth]
        if not bids or not asks: raise RamzinexMarketDataError("Empty bid or ask side")
        if bids[0]["price"]>=asks[0]["price"]: raise RamzinexMarketDataError("Crossed order book")
        now=datetime.now(UTC)
        return {"exchange":self.name,"pair_id":pair_id,"bids":bids,"asks":asks,"best_bid":bids[0]["price"],"best_ask":asks[0]["price"],
                "mid_price":(bids[0]["price"]+asks[0]["price"])/2,"spread_pct":(asks[0]["price"]-bids[0]["price"])/((asks[0]["price"]+bids[0]["price"])/2)*100,
                "retrieved_at":now.isoformat(),"source_timestamp_ms":max((x["timestamp_ms"] or 0 for x in bids+asks),default=0) or None}
    def health(self):
        try: return {"provider":self.name,"status":"online","market_type":"spot","pairs_count":len(self.fetch_market_pairs())}
        except RamzinexMarketDataError as exc: return {"provider":self.name,"status":"unavailable","market_type":"spot","detail":str(exc)}
    def fetch_ohlcv(self,symbol,timeframe,limit=200):
        raise NotImplementedError("Historical OHLCV endpoint not verified; ticker/order-book snapshots only")
