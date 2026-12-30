import json, urllib.request
from decimal import Decimal
from .base import PublicMarketAdapter, AdapterCapabilities
class NobitexPublicAdapter(PublicMarketAdapter):
    venue = "nobitex"
    capabilities = AdapterCapabilities(rest_orderbook=True, websocket_orderbook=False,
        trades=False, candles=False, market_types=("SPOT","MARGIN"), requires_auth=False)
    def __init__(self, base_url="https://apiv2.nobitex.ir", timeout=10):
        self.base_url, self.timeout = base_url.rstrip("/"), timeout
    def _get(self, path):
        req = urllib.request.Request(self.base_url+path,
            headers={"Accept":"application/json","User-Agent":"AtlasEdge/0.1 read-only"})
        with urllib.request.urlopen(req,timeout=self.timeout) as response:
            if response.status != 200: raise RuntimeError(f"http_{response.status}")
            data = json.loads(response.read().decode("utf-8"))
        if not isinstance(data,dict): raise ValueError("response_not_object")
        return data
    def fetch_orderbook(self,symbol):
        if not symbol or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for c in symbol):
            raise ValueError("invalid_symbol")
        return self._get(f"/v3/orderbook/{symbol}")
    def normalize_orderbook(self,symbol,payload):
        if not all(k in payload for k in ("bids","asks","lastUpdate")):
            raise ValueError("orderbook_schema_mismatch")
        def levels(rows):
            out=[]
            for row in rows:
                if not isinstance(row,(list,tuple)) or len(row)<2:
                    raise ValueError("invalid_level")
                p,q=Decimal(str(row[0])),Decimal(str(row[1]))
                if not p.is_finite() or not q.is_finite() or p<=0 or q<0:
                    raise ValueError("invalid_decimal_level")
                out.append([format(p,"f"),format(q,"f")])
            return out
        bids, asks = levels(payload["bids"]), levels(payload["asks"])
        if any(Decimal(bids[i][0]) < Decimal(bids[i+1][0]) for i in range(len(bids)-1)):
            raise ValueError("bids_not_descending")
        if any(Decimal(asks[i][0]) > Decimal(asks[i+1][0]) for i in range(len(asks)-1)):
            raise ValueError("asks_not_ascending")
        if bids and asks and Decimal(bids[0][0]) >= Decimal(asks[0][0]):
            raise ValueError("crossed_orderbook")
        stamp = int(payload["lastUpdate"])
        if stamp <= 0: raise ValueError("invalid_last_update")
        last = payload.get("lastTradePrice")
        return {"symbol":symbol,"bids":bids,"asks":asks,"last_update_ms":stamp,
          "last_trade_price":format(Decimal(str(last)),"f") if last not in (None,"") else ""}