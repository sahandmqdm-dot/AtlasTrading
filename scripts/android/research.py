#!/usr/bin/env python3
"""Atlas historical research CLI. Public-data only; never sends trading orders."""
from __future__ import annotations
import argparse,json,sys,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.research.ingest import ingest_bybit_linear, ingest_bitget_history, ingest_bitget_funding_history, capture_bitget_order_book
from atlas.research.oos_validation import validate_oos
from atlas.market_data.ramzinex import RamzinexMarketDataProvider
from atlas.research.statistical_comparison import summarize_returns
from atlas.research.ict_vwap_rsi_backtest import compare_ict_vwap_rsi, validate_ict_vwap_rsi_oos
DB=Path(os.environ.get('ATLAS_RESEARCH_DB', str(ROOT/'runtime'/'state'/'research_ohlcv.sqlite3'))).expanduser()

def main():
    parser=argparse.ArgumentParser(description='Read-only Atlas research data tools')
    sub=parser.add_subparsers(dest='command',required=True)
    ing=sub.add_parser('ingest',help='Fetch a bounded batch of Bybit Linear public OHLCV candles')
    ing.add_argument('--symbol',default='BTCUSDT');ing.add_argument('--timeframe',default='15m');ing.add_argument('--limit',type=int,default=1000)
    hist=sub.add_parser('history',help='Paginate Bitget USDT linear public OHLCV history')
    hist.add_argument('--symbol',default='BTCUSDT');hist.add_argument('--timeframe',default='15m')
    hist.add_argument('--days',type=int,default=30);hist.add_argument('--page-limit',type=int,default=200)
    book=sub.add_parser('capture-orderbook',help='Capture one exchange-timestamped Bitget top-of-book spread snapshot')
    book.add_argument('--symbol',default='BTCUSDT');book.add_argument('--depth',type=int,default=50)
    fund=sub.add_parser('funding-history',help='Fetch realized Bitget USDT-perpetual funding settlements (up to 90 days)')
    fund.add_argument('--symbol',default='BTCUSDT');fund.add_argument('--days',type=int,default=90);fund.add_argument('--page-size',type=int,default=100)
    rx=sub.add_parser('ramzinex-markets',help='Fetch read-only Ramzinex public pair/ticker snapshot (no candle claims)')
    rx.add_argument('--quote',choices=['IRR','USDT','ALL'],default='ALL');rx.add_argument('--min-volume',type=float,default=0.0);rx.add_argument('--top',type=int,default=20)
    cmp=sub.add_parser('compare-ict',help='Matched historical ICT / ICT+VWAP / ICT+VWAP+RSI comparison')
    cmp.add_argument('--symbol',default='BTCUSDT');cmp.add_argument('--timeframe',default='15m')
    cmp.add_argument('--warmup',type=int,default=60);cmp.add_argument('--horizon',type=int,default=32)
    cmp.add_argument('--fee-bps',type=float,default=5);cmp.add_argument('--slippage-bps',type=float,default=2);cmp.add_argument('--funding-bps-8h',type=float,default=1)
    iv=sub.add_parser('validate-ict',help='Walk-forward OOS validation for ICT A/B/C variants')
    iv.add_argument('--symbol',default='BTCUSDT');iv.add_argument('--timeframe',default='15m')
    iv.add_argument('--train',type=int,default=1000);iv.add_argument('--test',type=int,default=500);iv.add_argument('--step',type=int,default=500)
    iv.add_argument('--horizon',type=int,default=32);iv.add_argument('--fee-bps',type=float,default=5);iv.add_argument('--slippage-bps',type=float,default=2);iv.add_argument('--funding-bps-8h',type=float,default=1)
    val=sub.add_parser('validate',help='Run fixed-rule out-of-sample folds on stored candles')
    val.add_argument('--symbol',default='BTCUSDT');val.add_argument('--timeframe',default='15m')
    val.add_argument('--train',type=int,default=500);val.add_argument('--test',type=int,default=200);val.add_argument('--step',type=int,default=None)
    val.add_argument('--horizon',type=int,default=32);val.add_argument('--fee-bps',type=float,default=5);val.add_argument('--slippage-bps',type=float,default=2);val.add_argument('--funding-bps-8h',type=float,default=1)
    args=parser.parse_args();store=OHLCVDatasetStore(DB)
    if args.command=='ingest':
        result=ingest_bybit_linear(args.symbol,args.timeframe,limit=args.limit,store=store)
    elif args.command=='history':
        result=ingest_bitget_history(args.symbol,args.timeframe,days=args.days,limit_per_page=args.page_limit,store=store)
        result['database']=str(DB)
    elif args.command=='validate-ict':
        candles=store.get_candles(args.symbol,args.timeframe)
        funding = store.get_funding_rates(args.symbol)
        spreads = store.get_order_book_snapshots(args.symbol)
        spread_coverage_complete = bool(spreads and spreads[0]['timestamp'] <= candles[0].timestamp and spreads[-1]['timestamp'] >= candles[-1].timestamp)
        usable_spreads = spreads if spread_coverage_complete else None
        result=validate_ict_vwap_rsi_oos(candles,train_bars=args.train,test_bars=args.test,step_bars=args.step,horizon=args.horizon,fee_bps=args.fee_bps,slippage_bps=args.slippage_bps,funding_bps_per_8h=args.funding_bps_8h,funding_rate_by_timestamp=funding if funding else None,spread_snapshots=usable_spreads)
        result['spread_snapshot_count'] = len(spreads)
        result['spread_coverage_complete'] = spread_coverage_complete
        result['funding_manifest'] = store.funding_manifest(args.symbol)
        result['database']=str(DB)
        report_path=ROOT/'runtime'/'state'/f'ict_vwap_rsi_oos_{args.symbol}_{args.timeframe}.json'
        report_path.parent.mkdir(parents=True,exist_ok=True)
        report_path.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8')
        result['report_file']=str(report_path)
    elif args.command=='compare-ict':
        candles=store.get_candles(args.symbol,args.timeframe)
        funding = store.get_funding_rates(args.symbol)
        spreads = store.get_order_book_snapshots(args.symbol)
        spread_coverage_complete = bool(spreads and spreads[0]['timestamp'] <= candles[0].timestamp and spreads[-1]['timestamp'] >= candles[-1].timestamp)
        usable_spreads = spreads if spread_coverage_complete else None
        result=compare_ict_vwap_rsi(candles,warmup=args.warmup,horizon=args.horizon,fee_bps=args.fee_bps,slippage_bps=args.slippage_bps,funding_bps_per_8h=args.funding_bps_8h,funding_rate_by_timestamp=funding if funding else None,spread_snapshots=usable_spreads)
        result['spread_snapshot_count'] = len(spreads)
        result['spread_coverage_complete'] = spread_coverage_complete
        result['funding_manifest'] = store.funding_manifest(args.symbol)
        result['database']=str(DB)
        report_path=ROOT/'runtime'/'state'/f'ict_vwap_rsi_{args.symbol}_{args.timeframe}.json'
        report_path.parent.mkdir(parents=True,exist_ok=True)
        report_path.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8')
        result['report_file']=str(report_path)
    elif args.command=='capture-orderbook':
        result=capture_bitget_order_book(args.symbol,store=store,depth=args.depth)
        result['database']=str(DB)
    elif args.command=='funding-history':
        result=ingest_bitget_funding_history(args.symbol,days=args.days,store=store,page_size=args.page_size)
        result['database']=str(DB)
    elif args.command=='ramzinex-markets':
        if args.min_volume<0 or args.top<1: parser.error('--min-volume must be >=0 and --top >=1')
        provider=RamzinexMarketDataProvider();rows=provider.fetch_market_pairs()
        rows=[r for r in rows if (args.quote=='ALL' or r['quote']==args.quote) and r['quote_volume_24h']>=args.min_volume]
        rows.sort(key=lambda r:r['quote_volume_24h'],reverse=True)
        result={'status':'SNAPSHOT_ONLY','provider':'ramzinex','market_type':'spot','quote_filter':args.quote,'quote_unit_note':'IRR is Rial (1 Toman = 10 Rial); USDT quote values remain USDT and are not converted.','min_quote_volume':args.min_volume,'markets_count':len(rows),'top_markets':rows[:args.top],'all_markets':rows,'warning':'24h ticker snapshot only; no verified historical candle endpoint and no backtest-ready data.'}
        report_path=ROOT/'runtime'/'state'/'ramzinex_markets.json';report_path.parent.mkdir(parents=True,exist_ok=True)
        report_path.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8');result['report_file']=str(report_path)
    else:
        candles=store.get_candles(args.symbol,args.timeframe)
        result=validate_oos(candles,train_bars=args.train,test_bars=args.test,step_bars=args.step,horizon=args.horizon,fee_bps=args.fee_bps,slippage_bps=args.slippage_bps,funding_bps_per_8h=args.funding_bps_8h)
        result['dataset_manifest']=store.manifest(args.symbol,args.timeframe)
        result['database']=str(DB)
        result['strategy_under_test']='mobile_predictor_walk_forward'
        result['trade_distribution_statistics']=summarize_returns([t['net_r'] for t in result.get('trades',[])])
        report_path=ROOT/'runtime'/'state'/'oos_report.json'
        report_path.parent.mkdir(parents=True,exist_ok=True)
        report_path.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8')
        result['report_file']=str(report_path)
    if args.command=='ramzinex-markets':
        brief={k:v for k,v in result.items() if k not in {'all_markets'}}
        print(json.dumps(brief,indent=2,ensure_ascii=False))
    else:
        # Avoid dumping full OHLCV snapshots into terminal logs. The full
        # provenance manifest remains available in the SQLite dataset.
        brief={k:v for k,v in result.items() if k not in {'dataset_snapshot'}}
        print(json.dumps(brief,indent=2,ensure_ascii=False,default=str))
if __name__=='__main__':main()
