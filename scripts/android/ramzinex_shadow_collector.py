#!/usr/bin/env python3
"""Bounded read-only Ramzinex order-book capture with optional Bitget mark comparison."""
from __future__ import annotations
import argparse, json, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from atlas.market_data.ramzinex import RamzinexMarketDataProvider
from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.research.ramzinex_shadow import compare_basis
from atlas.operations.storage_health import storage_health

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--symbols',default='BTC,ETH,SOL,XRP,DOGE')
    ap.add_argument('--interval-seconds',type=int,default=60)
    ap.add_argument('--retention-days',type=int,default=7)
    ap.add_argument('--depth',type=int,default=10)
    ap.add_argument('--once',action='store_true')
    ap.add_argument('--output',default='runtime/state/ramzinex_shadow')
    args=ap.parse_args()
    if args.interval_seconds<15 or not 1<=args.retention_days<=30 or not 1<=args.depth<=50: ap.error('interval >=15s, retention 1..30d, depth 1..50 required')
    symbols={s.strip().upper() for s in args.symbols.split(',') if s.strip()}
    if not symbols: ap.error('at least one symbol required')
    capacity=storage_health(ROOT)
    if not capacity["research_writes_allowed"]:
        print(json.dumps({"status":"paused","reason":"STORAGE_CAPACITY_GUARD","storage":capacity}),flush=True)
        return 4
    out=Path(args.output); out.mkdir(parents=True,exist_ok=True)
    local=RamzinexMarketDataProvider(timeout_seconds=8); global_provider=BitgetMarketDataProvider(timeout_seconds=8)
    while True:
        capacity=storage_health(ROOT)
        if not capacity["research_writes_allowed"]:
            print(json.dumps({"status":"paused","reason":"STORAGE_CAPACITY_GUARD","storage":capacity}),flush=True)
            return 4
        started=time.monotonic(); now=datetime.now(timezone.utc); target=out/f"ramzinex-shadow-{now:%Y-%m-%d}.jsonl"
        try:
            pairs=local.fetch_market_pairs()
            by_symbol={p['base']:p for p in pairs if p['quote']=='USDT' and p['base'] in symbols}
            records=[]
            for symbol in sorted(symbols):
                pair=by_symbol.get(symbol)
                if not pair: records.append({'timestamp':now.isoformat(),'symbol':symbol,'status':'NO_RAMZINEX_USDT_PAIR'}); continue
                try:
                    book=local.fetch_order_book(int(pair['pair_id']),depth=args.depth)
                    rec={'timestamp':now.isoformat(),'symbol':symbol,'status':'OK','pair_id':pair['pair_id'],'quote':'USDT','order_book':book,'local_book_timestamp_quality':'RETRIEVAL_TIME_ONLY','local_book_exchange_timestamp_verified':False}
                    try:
                        mark=global_provider.fetch_mark_price(symbol+'USDT'); rec['global_mark']=mark
                        rec['basis']=compare_basis(book,mark,ramzinex_quote='USDT',global_quote='USDT')
                    except Exception as exc: rec['global_mark_error']=type(exc).__name__
                    records.append(rec)
                except Exception as exc: records.append({'timestamp':now.isoformat(),'symbol':symbol,'status':'LOCAL_BOOK_ERROR','error':type(exc).__name__})
            with target.open('a',encoding='utf-8') as f:
                for rec in records: f.write(json.dumps(rec,separators=(',',':'),ensure_ascii=False)+chr(10))
            cutoff=now-timedelta(days=args.retention_days)
            for file in out.glob('ramzinex-shadow-*.jsonl'):
                try:
                    if datetime.strptime(file.stem[-10:],'%Y-%m-%d').replace(tzinfo=timezone.utc)<cutoff: file.unlink()
                except ValueError: pass
            print(json.dumps({'timestamp':now.isoformat(),'records':len(records),'ok':sum(r['status']=='OK' for r in records),'file':str(target)},ensure_ascii=False),flush=True)
        except Exception as exc: print(json.dumps({'timestamp':now.isoformat(),'cycle_error':type(exc).__name__}),flush=True)
        if args.once: return
        time.sleep(max(1,args.interval_seconds-(time.monotonic()-started)))

if __name__=='__main__': raise SystemExit(main())
