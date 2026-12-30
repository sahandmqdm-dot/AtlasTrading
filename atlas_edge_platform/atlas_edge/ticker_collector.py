from __future__ import annotations
import argparse
import asyncio
import email.utils
import json
import sqlite3
import time
import urllib.request
import signal
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .domain import EventKind, MarketEvent, MarketType
from .storage import EventStore

VENUES = ("gate", "bitget", "bybit", "mexc", "kucoin")
ASSET_PRIORITY = {"BTC":0,"XBT":0,"ETH":1,"SOL":2,"XRP":3,"DOGE":4,"BNB":5,"ADA":6,"LINK":7,"AVAX":8,"DOT":9,"TRX":10}


class TickerSourceError(RuntimeError):
    pass


def as_ms(value):
    if value is None or value == "":
        return None
    try:
        n = int(Decimal(str(value)))
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return None
    if n > 10**17:
        n //= 1_000_000
    elif n > 10**14:
        n //= 1_000
    elif n < 10**11:
        n *= 1000
    return n if n > 0 else None


def iso_ms(value):
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(timespec="milliseconds")


def decimal_string(value, positive=False):
    if value is None or value == "":
        return None
    try:
        n = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not n.is_finite() or (positive and n <= 0):
        return None
    return format(n.normalize(), "f")


def pick(row, *keys):
    for key in keys:
        if row.get(key) not in (None, ""):
            return row[key]
    return None


def _http_get(url, timeout=25):
    started = time.monotonic()
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent":"Atlas-ReadOnly-TickerCollector/1.0",
            "Accept":"application/json",
            "Accept-Encoding":"identity",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        status = response.status
        date_header = response.headers.get("Date")
        body = response.read()
    received = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    server_ms = None
    if date_header:
        try:
            server_ms = int(email.utils.parsedate_to_datetime(date_header).timestamp()*1000)
        except (TypeError, ValueError, OverflowError):
            pass
    if status != 200:
        raise TickerSourceError(f"http_status:{status}")
    return json.loads(body), {
        "server_ms":server_ms,
        "received_at":received,
        "rtt_ms":round((time.monotonic()-started)*1000,2),
        "response_bytes":len(body),
    }


def _list(payload):
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        return [payload]
    return []


def normalize_payload(venue, row, ticker=None):
    ticker = ticker or row
    values = {
        "last_price":decimal_string(pick(ticker,"last","lastPr","lastPrice","price","lastTradePrice"),True),
        "bid_price":decimal_string(pick(ticker,"highest_bid","bidPr","bid1","bestBidPrice","bid1Price"),True),
        "ask_price":decimal_string(pick(ticker,"lowest_ask","askPr","ask1","bestAskPrice","ask1Price"),True),
        "mark_price":decimal_string(pick(row,"mark_price","markPrice","fairPrice"),True),
        "index_price":decimal_string(pick(row,"index_price","indexPrice"),True),
        "funding_rate":decimal_string(pick(row,"funding_rate","fundingRate","fundingFeeRate")),
        "predicted_funding_rate":decimal_string(pick(row,"predictedFundingFeeRate","predictedFundingRate")),
        "open_interest":decimal_string(pick(row,"total_size","holdingAmount","holdVol","openInterest")),
        "volume_24h":decimal_string(pick(row,"volume_24h_base","baseVolume","volume24","volumeOf24h","volume24h","volume_24h")),
        "quote_volume_24h":decimal_string(pick(row,"volume_24h_quote","volume_24h_usd","usdtVolume","amount24")),
        "turnover_24h":decimal_string(pick(row,"volume_24h_settle","turnoverOf24h","turnover24h")),
        "high_24h":decimal_string(pick(row,"high_24h","high24h","high24Price"),True),
        "low_24h":decimal_string(pick(row,"low_24h","low24h","low24Price"),True),
        "price_change_24h":decimal_string(pick(row,"change_percentage","change24h","riseFallRate","price24hPcnt")),
        "next_funding_time_ms":as_ms(pick(row,"nextFundingRateDateTime","nextFundingTime","nextSettleTime")),
        "last_trade_ts_ms":None,
        "best_bid_size":decimal_string(pick(ticker,"highest_size","bestBidSize","bidSize","bidSz")),
        "best_ask_size":decimal_string(pick(ticker,"lowest_size","bestAskSize","askSize","askSz")),
    }
    if venue == "mexc":
        values["last_trade_ts_ms"] = as_ms(row.get("timestamp"))
    elif venue == "kucoin":
        values["last_trade_ts_ms"] = as_ms(ticker.get("ts"))
    return values


# Stable helper aliases used by regression tests and internal diagnostics.
_as_ms = as_ms
_decimal = decimal_string


def _http_date_ms(value):
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


_ticker_payload = normalize_payload


def received_ms(meta):
    value = meta.get("received_at")
    if not value:
        return meta.get("server_ms")
    return int(datetime.fromisoformat(value).timestamp() * 1000)


def fetch_gate():
    payload, meta = _http_get("https://api.gateio.ws/api/v4/futures/usdt/tickers")
    rows = _list(payload)
    records = []
    for row in rows:
        symbol = row.get("contract")
        observed = as_ms(row.get("cur_time")) or meta["server_ms"]
        available = received_ms(meta)
        if symbol and observed and available:
            records.append((str(symbol),row,row,observed,available,"gate_rest_futures_tickers",None))
    meta["raw_rows"] = len(rows)
    return records,meta


def fetch_bitget():
    payload, meta = _http_get("https://api.bitget.com/api/v2/mix/market/tickers?productType=USDT-FUTURES")
    if not isinstance(payload,dict) or str(payload.get("code")) != "00000":
        raise TickerSourceError(f"bitget_api_error:{payload!r}"[:300])
    rows = _list(payload.get("data"))
    records = []
    for row in rows:
        symbol = row.get("symbol")
        observed = as_ms(row.get("ts")) or as_ms(payload.get("requestTime")) or meta["server_ms"]
        available = received_ms(meta)
        if symbol and observed and available:
            records.append((str(symbol),row,row,observed,available,"bitget_rest_all_tickers",str(row.get("ts") or "")))
    meta["raw_rows"] = len(rows)
    return records,meta


def fetch_mexc():
    payload, meta = _http_get("https://contract.mexc.com/api/v1/contract/ticker")
    if not isinstance(payload,dict) or payload.get("success") is not True:
        raise TickerSourceError(f"mexc_api_error:{payload!r}"[:300])
    rows = _list(payload.get("data"))
    records = []
    # Exchange time is observed_at; local response receipt is available_at. HTTP Date remains a clock reference.
    available = received_ms(meta)
    for row in rows:
        symbol = row.get("symbol")
        observed = as_ms(row.get("timestamp")) or available
        if symbol and observed and available:
            records.append((str(symbol),row,row,observed,available,"mexc_rest_all_contract_tickers",str(row.get("timestamp") or "")))
    meta["raw_rows"] = len(rows)
    return records,meta


def fetch_kucoin():
    contracts_payload, contracts_meta = _http_get("https://api-futures.kucoin.com/api/v1/contracts/active")
    tickers_payload, tickers_meta = _http_get("https://api-futures.kucoin.com/api/v1/allTickers")
    if contracts_payload.get("code") != "200000" or tickers_payload.get("code") != "200000":
        raise TickerSourceError("kucoin_api_error")
    contracts = _list(contracts_payload.get("data"))
    tickers = _list(tickers_payload.get("data"))
    ticker_map = {str(x.get("symbol")):x for x in tickers if x.get("symbol")}
    server_ms = max(x for x in (contracts_meta["server_ms"],tickers_meta["server_ms"]) if x is not None) if (contracts_meta["server_ms"] or tickers_meta["server_ms"]) else None
    received_at_ms = received_ms(tickers_meta)
    records=[]
    for row in contracts:
        symbol=row.get("symbol")
        ticker=ticker_map.get(str(symbol))
        observed = as_ms(ticker.get("ts") or ticker.get("time")) if ticker else None
        observed = observed or server_ms
        if symbol and ticker and received_at_ms and observed:
            records.append((str(symbol),row,ticker,observed,received_at_ms,"kucoin_rest_contracts_and_all_tickers",str(ticker.get("sequence") or "")))
    return records,{
        "raw_rows":len(contracts),
        "raw_ticker_rows":len(tickers),
        "response_bytes":contracts_meta["response_bytes"]+tickers_meta["response_bytes"],
        "rtt_ms":contracts_meta["rtt_ms"]+tickers_meta["rtt_ms"],
        "server_ms":server_ms,
        "received_at":tickers_meta["received_at"],
    }


def fetch_bybit():
    payload,meta=_http_get("https://api.bybit.kz/v5/market/tickers?category=linear&limit=1000")
    if not isinstance(payload,dict) or payload.get("retCode") != 0:
        raise TickerSourceError(f"bybit_api_error:{payload!r}"[:300])
    result=payload.get("result") or {}
    if result.get("nextPageCursor"):
        raise TickerSourceError("bybit_ticker_pagination_not_exhausted")
    rows=_list(result.get("list"))
    observed=as_ms(payload.get("time")) or meta["server_ms"]
    available=received_ms(meta)
    records=[]
    for row in rows:
        symbol=row.get("symbol")
        if symbol and observed and available:
            records.append((str(symbol),row,row,observed,available,"bybit_rest_linear_all_tickers",str(row.get("seq") or "")))
    meta["raw_rows"]=len(rows)
    return records,meta


FETCHERS={"gate":fetch_gate,"bitget":fetch_bitget,"mexc":fetch_mexc,"kucoin":fetch_kucoin,"bybit":fetch_bybit}


def load_catalog(path, limit_per_venue):
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    db=sqlite3.connect(uri,uri=True,timeout=20)
    db.row_factory=sqlite3.Row
    try:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise TickerSourceError("catalog_integrity_failed")
        grouped={v:[] for v in VENUES}
        for row in db.execute("SELECT exchange,symbol,base,quote,settle,contract_type,status FROM instruments WHERE active=1"):
            venue=row["exchange"]
            if venue not in grouped:
                continue
            if str(row["quote"]).upper()!="USDT" or str(row["settle"]).upper()!="USDT":
                raise TickerSourceError(f"non_usdt_catalog:{venue}:{row['symbol']}")
            if "PERPETUAL" not in str(row["contract_type"]).upper():
                raise TickerSourceError(f"non_perpetual_catalog:{venue}:{row['symbol']}")
            if str(row["status"]).strip().lower() not in {"trading","open","active","normal","0","live"}:
                raise TickerSourceError(f"inactive_catalog:{venue}:{row['symbol']}")
            grouped[venue].append((str(row["symbol"]),str(row["base"] or "")))
        output={}
        for venue,items in grouped.items():
            if not items or len({x[0] for x in items})!=len(items):
                raise TickerSourceError(f"catalog_empty_or_duplicate:{venue}")
            items.sort(key=lambda x:(ASSET_PRIORITY.get(x[1].upper(),100),x[0].upper()))
            selected=items if limit_per_venue==0 else items[:limit_per_venue]
            output[venue]=[x[0] for x in selected]
        return output
    finally:
        db.close()


class TickerUniverseCollector:
    def __init__(self,*,catalog_path,database_path,limit_per_venue=15,interval_seconds=30,duration_seconds=60,max_age_ms=5000):
        if limit_per_venue<0 or interval_seconds<2 or duration_seconds<0 or max_age_ms<100:
            raise ValueError("invalid_ticker_collector_limits")
        self.catalog_path=Path(catalog_path)
        self.database_path=Path(database_path)
        self.limit_per_venue=limit_per_venue
        self.interval_seconds=float(interval_seconds)
        self.duration_seconds=float(duration_seconds)
        self.max_age_ms=int(max_age_ms)
        self.store=EventStore(self.database_path)
        self.catalog={}
        self.cycles=[]
        self.stop=asyncio.Event()

    def build_events(self,venue,records,meta):
        expected=set(self.catalog[venue])
        by_symbol={x[0]:x for x in records}
        if len(by_symbol)!=len(records):
            raise TickerSourceError(f"duplicate_ticker_symbols:{venue}")
        missing=expected-set(by_symbol)
        if missing:
            raise TickerSourceError(f"ticker_coverage_incomplete:{venue}:matched={len(expected)-len(missing)}:expected={len(expected)}:missing={sorted(missing)[:10]}")
        events=[]
        for symbol in self.catalog[venue]:
            _,row,ticker,observed,available,source,sequence=by_symbol[symbol]
            payload=normalize_payload(venue,row,ticker)
            event=MarketEvent.create(
                venue=venue,symbol=symbol,market_type=MarketType.PERPETUAL,
                kind=EventKind.TICKER,payload=payload,exchange_ts_ms=observed,
                source=source,sequence=sequence,snapshot_id=f"{venue}-ticker-{available}",
                observed_at=iso_ms(observed),available_at=iso_ms(available),
                received_at=meta.get("received_at") or datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            )
            events.append(event)
        return events

    def _events_from_venue(self, venue, records, meta):
        # Compatibility helper for tests and diagnostics using named record fields.
        normalized = []
        for item in records:
            available = item["available_ms"]
            observed = item.get("observed_ms", available)
            normalized.append((
                item["symbol"], item.get("row") or {},
                item.get("ticker_row") or item.get("row") or {},
                observed, available, item["source"], item.get("sequence"),
            ))
        return self.build_events(venue, normalized, meta)

    async def _fetch_and_persist_venue(self, venue):
        started = time.monotonic()
        try:
            records, meta = await asyncio.to_thread(FETCHERS[venue])
            events = self.build_events(venue, records, meta)
            storage = await asyncio.to_thread(
                self.store.append_ticker_snapshots, events, self.max_age_ms
            )
            return {
                "venue": venue,
                "report": {
                    "status": "READY",
                    "expected": len(self.catalog[venue]),
                    "matched": len(events),
                    "raw_rows": meta.get("raw_rows"),
                    "response_bytes": meta.get("response_bytes"),
                    "rtt_ms": meta.get("rtt_ms"),
                    "source": events[0].source if events else None,
                    "storage": storage,
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                },
            }
        except Exception as exc:
            return {
                "venue": venue,
                "report": {
                    "status": "ERROR",
                    "error": f"{type(exc).__name__}:{exc}"[:500],
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                },
            }

    async def run_cycle(self):
        results = await asyncio.gather(*(
            self._fetch_and_persist_venue(venue) for venue in VENUES
        ))
        report = {}
        totals = {
            "received": 0, "state_updated": 0, "events_inserted": 0,
            "unchanged": 0, "duplicates": 0, "rejected": 0, "reasons": {},
        }
        collected = expected = 0
        for item in results:
            venue = item["venue"]
            venue_report = item["report"]
            report[venue] = venue_report
            expected += len(self.catalog[venue])
            if venue_report["status"] != "READY":
                continue
            collected += int(venue_report.get("matched", 0))
            storage = venue_report.get("storage", {})
            for key in ("received", "state_updated", "events_inserted",
                        "unchanged", "duplicates", "rejected"):
                totals[key] += int(storage.get(key, 0))
            for code, count in storage.get("reasons", {}).items():
                totals["reasons"][code] = totals["reasons"].get(code, 0) + int(count)
        report["storage"] = totals
        report["collected_symbols"] = collected
        report["expected_symbols"] = expected
        report["received_at"] = datetime.now(timezone.utc).isoformat()
        return report

    def state_count(self):
        with self.store.connect() as db:
            return db.execute("SELECT COUNT(*) FROM ticker_state").fetchone()[0]

    async def run(self):
        self.catalog=load_catalog(self.catalog_path,self.limit_per_venue)
        if self.store.schema_check()!="ok":
            raise RuntimeError("ticker_store_integrity_failed")
        started=time.monotonic()
        deadline=None if self.duration_seconds==0 else started+self.duration_seconds
        while not self.stop.is_set():
            cycle_started=time.monotonic()
            report=await self.run_cycle()
            self.cycles.append(report)
            print("TICKER_CYCLE "+json.dumps({
                "received_at":report.get("received_at"),
                "collected_symbols":report.get("collected_symbols"),
                "expected_symbols":report.get("expected_symbols"),
                "storage":report.get("storage"),
                "venues":{v:{"status":report.get(v,{}).get("status"),
                             "matched":report.get(v,{}).get("matched"),
                             "error":report.get(v,{}).get("error")}
                          for v in VENUES},
            },ensure_ascii=False,separators=(",",":")),flush=True)
            if deadline is not None and time.monotonic()>=deadline:
                break
            delay=max(0,self.interval_seconds-(time.monotonic()-cycle_started))
            if deadline is not None:
                delay=min(delay,max(0,deadline-time.monotonic()))
            if delay>0:
                try:
                    await asyncio.wait_for(self.stop.wait(),timeout=delay)
                except asyncio.TimeoutError:
                    pass
        final={
            "status":"STOPPED","duration_seconds":self.duration_seconds,
            "interval_seconds":self.interval_seconds,"cycles":len(self.cycles),
            "symbols_per_venue":{v:len(self.catalog[v]) for v in VENUES},
            "expected_symbols":sum(map(len,self.catalog.values())),
            "cycle_reports":self.cycles,"ticker_state_rows":self.state_count(),
            "database_path":str(self.database_path),
            "database_integrity":"NOT_CHECKED_ON_LIVE_INGEST",
            "schema_status":self.store.schema_check(),
            "trading_enabled":False,"private_account_api":False,
        }
        print(json.dumps(final,indent=2,ensure_ascii=False,default=str),flush=True)
        return final


def main():
    parser=argparse.ArgumentParser(description="Atlas read-only all-symbol USDT perpetual ticker sampler")
    parser.add_argument("--catalog",required=True)
    parser.add_argument("--database",required=True)
    parser.add_argument("--limit-per-venue",type=int,default=15)
    parser.add_argument("--allow-full-catalog",action="store_true")
    parser.add_argument("--interval-seconds",type=float,default=30)
    parser.add_argument("--duration-seconds",type=float,default=60)
    parser.add_argument("--max-age-ms",type=int,default=5000)
    args=parser.parse_args()
    if args.limit_per_venue==0 and not args.allow_full_catalog:
        parser.error("--limit-per-venue 0 requires --allow-full-catalog")
    if args.limit_per_venue>0 and args.allow_full_catalog:
        parser.error("--allow-full-catalog requires --limit-per-venue 0")
    collector=TickerUniverseCollector(
        catalog_path=args.catalog,database_path=args.database,
        limit_per_venue=args.limit_per_venue,interval_seconds=args.interval_seconds,
        duration_seconds=args.duration_seconds,max_age_ms=args.max_age_ms,
    )
    async def serve():
        loop=asyncio.get_running_loop()
        for sig in (signal.SIGINT,signal.SIGTERM):
            try:
                loop.add_signal_handler(sig,collector.stop.set)
            except (NotImplementedError,RuntimeError):
                pass
        await collector.run()
    asyncio.run(serve())


if __name__=="__main__":
    main()
