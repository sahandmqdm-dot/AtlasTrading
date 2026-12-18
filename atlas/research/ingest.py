"""Read-only historical OHLCV acquisition and persistent dataset ingestion."""
from __future__ import annotations
from datetime import UTC, datetime
from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.market_data.okx import OKXMarketDataProvider
from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.trading.backtest import _timeframe_seconds


def ingest_bybit_linear(symbol, timeframe, *, limit=1000, store, provider=None):
    """Fetch bounded public linear-futures candles and save only closed bars.

    Exchange's current candle is mutable until the interval closes. Excluding it
    prevents conflicts between repeated downloads and accidental use of unfinished
    bars in backtests.
    """
    normalized=symbol.strip().upper().replace('/','')
    if not normalized.endswith('USDT'):
        raise ValueError('Research ingestion currently permits USDT linear symbols only')
    if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=1000:
        raise ValueError('limit must be 1..1000')
    interval=_timeframe_seconds(timeframe)
    providers=([provider] if provider is not None else [
        BybitMarketDataProvider(market_type='linear'),
        OKXMarketDataProvider(timeout_seconds=8),
        BitgetMarketDataProvider(timeout_seconds=8),
    ])
    errors={}; source=None; candles=None
    for candidate in providers:
        try:
            fetch_symbol=normalized
            if getattr(candidate,'name','')=='okx': fetch_symbol=normalized[:-4]+'-USDT-SWAP'
            fetched=candidate.fetch_ohlcv(fetch_symbol,timeframe,limit=limit)
            if not fetched:
                raise RuntimeError('empty OHLCV response')
            candles=fetched; source=candidate; break
        except Exception as exc:
            errors[getattr(candidate,'name',candidate.__class__.__name__)]=str(exc)[:240]
    if candles is None:
        raise RuntimeError(f'All public linear data providers failed: {errors}')
    if not candles:
        raise RuntimeError('Provider returned empty OHLCV dataset')
    if any(c.timeframe!=timeframe or c.symbol.replace('-','').replace('/','').upper()!=normalized for c in candles):
        raise RuntimeError('Provider returned candles for a mismatched symbol/timeframe')
    now=datetime.now(UTC)
    closed=[c for c in candles if c.timestamp.astimezone(UTC).timestamp()+interval<=now.timestamp()]
    if not closed:
        raise RuntimeError('Provider returned no closed candles; dataset not updated')
    added=store.add_candles(closed)
    return {'symbol':normalized,'timeframe':timeframe,'provider':getattr(source,'name',source.__class__.__name__),'fallback_errors':errors,'fetched':len(candles),
            'closed_candles':len(closed),'skipped_incomplete':len(candles)-len(closed),
            'added':added,'duplicate_count':len(closed)-added,
            'manifest':store.manifest(normalized,timeframe)}
