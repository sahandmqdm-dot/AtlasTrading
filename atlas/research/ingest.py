"""Read-only historical OHLCV acquisition and persistent dataset ingestion."""
from __future__ import annotations
from datetime import UTC, datetime
from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.market_data.okx import OKXMarketDataProvider
from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.trading.backtest import _timeframe_seconds


def ingest_bybit_linear(symbol, timeframe, *, limit=1000, store, provider=None, snapshot_registry=None):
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
    snapshot = store.snapshot(normalized, timeframe, retrieved_at=now)
    snapshot_registration = snapshot_registry.register(snapshot) if snapshot_registry is not None else None
    return {'symbol':normalized,'timeframe':timeframe,'provider':getattr(source,'name',source.__class__.__name__),'fallback_errors':errors,'fetched':len(candles),
            'closed_candles':len(closed),'skipped_incomplete':len(candles)-len(closed),
            'added':added,'duplicate_count':len(closed)-added,
            'manifest':store.manifest(normalized,timeframe),
            'dataset_snapshot':snapshot,
            'snapshot_registration':snapshot_registration}


def ingest_bitget_history(symbol, timeframe, *, days, store, provider=None, limit_per_page=1000):
    """Paginate backward through Bitget public linear candles into an isolated dataset.

    Pages are committed incrementally. A provider conflict raises and stops the
    run; no source is silently substituted. The requested interval is UTC-based.
    """
    from datetime import timedelta
    from atlas.market_data.bitget import BitgetMarketDataProvider

    normalized = symbol.strip().upper().replace('/', '').replace('-', '')
    if not normalized.endswith('USDT'):
        raise ValueError('Only USDT linear perpetual symbols are supported')
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
        raise ValueError('days must be an integer from 1 to 90 (Bitget API maximum)')
    if isinstance(limit_per_page, bool) or not isinstance(limit_per_page, int) or not 1 <= limit_per_page <= 200:
        raise ValueError('limit_per_page must be 1..200 for Bitget history-candles')
    interval_ms = _timeframe_seconds(timeframe) * 1000
    client = provider or BitgetMarketDataProvider(timeout_seconds=12)
    now = datetime.now(UTC)
    start_ms = int((now - timedelta(days=days)).timestamp() * 1000)
    end_ms = int(now.timestamp() * 1000)
    page_end = end_ms
    total_fetched = total_added = pages = 0
    earliest = latest = None
    seen_oldest = set()

    while page_end > start_ms:
        rows = client.fetch_ohlcv(normalized, timeframe, limit_per_page,
                                  end_time_ms=page_end, historical=True)
        pages += 1
        if not rows:
            break
        rows = sorted(rows, key=lambda candle: candle.timestamp)
        timestamps = [int(c.timestamp.timestamp() * 1000) for c in rows]
        oldest = timestamps[0]
        newest = timestamps[-1]
        if oldest in seen_oldest:
            raise RuntimeError(f'Bitget pagination stalled at {oldest}')
        seen_oldest.add(oldest)
        closed = [c for c in rows if start_ms <= int(c.timestamp.timestamp() * 1000) and int(c.timestamp.timestamp() * 1000) + interval_ms <= int(now.timestamp() * 1000)]
        if closed:
            total_fetched += len(closed)
            total_added += store.add_candles(closed)
            earliest = min(earliest, closed[0].timestamp) if earliest else closed[0].timestamp
            latest = max(latest, closed[-1].timestamp) if latest else closed[-1].timestamp
        if oldest <= start_ms or len(rows) < limit_per_page:
            break
        # Bitget history-candles treats endTime as an interval boundary and
        # returns candles strictly before that boundary. Subtracting 1 ms makes
        # the API round down once more and silently skips one 15m bar per page.
        # Reuse the oldest returned timestamp as the next exclusive end boundary.
        next_end = oldest
        if next_end >= page_end:
            raise RuntimeError('Bitget pagination cursor did not move backward')
        page_end = next_end
        if pages > (days * 24 * 60 // max(1, _timeframe_seconds(timeframe) // 60) // limit_per_page) + 10:
            raise RuntimeError('Bitget pagination exceeded safety page limit')

    manifest = store.manifest(normalized, timeframe)
    if total_fetched == 0:
        raise RuntimeError('No closed candles returned for requested history window')
    return {
        'symbol': normalized, 'timeframe': timeframe, 'provider': getattr(client, 'name', 'bitget'),
        'requested_days': days, 'coverage_days': round((latest - earliest).total_seconds() / 86400, 3),
        'coverage_complete': earliest.timestamp() * 1000 <= start_ms + interval_ms,
        'pages': pages, 'fetched_closed': total_fetched,
        'added': total_added, 'duplicates': total_fetched - total_added,
        'first_fetched_timestamp': earliest.isoformat(), 'last_fetched_timestamp': latest.isoformat(),
        'manifest': manifest,
    }


def ingest_bitget_funding_history(symbol, *, days=90, store, provider=None, page_size=100):
    """Fetch up to 90 days of realized Bitget funding settlements without synthesis."""
    from datetime import timedelta
    from atlas.market_data.bitget import BitgetMarketDataProvider
    normalized = symbol.strip().upper().replace("/", "").replace("-", "")
    if not normalized.endswith("USDT"):
        raise ValueError("Only USDT perpetual funding history is supported")
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
        raise ValueError("days must be an integer from 1 to 90")
    if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 100:
        raise ValueError("page_size must be 1..100")
    client = provider or BitgetMarketDataProvider(timeout_seconds=12)
    now = datetime.now(UTC)
    start = now - timedelta(days=days)
    all_rows = []
    seen = set()
    pages = 0
    while True:
        page = client.fetch_funding_rate_history(normalized, page_size=page_size, page_no=pages + 1)
        pages += 1
        if not page:
            break
        received_at = datetime.now(UTC)
        for row in page:
            ts = row["timestamp"].astimezone(UTC)
            if ts >= start and ts <= now:
                key = ts.isoformat()
                if key in seen:
                    raise RuntimeError(f"Duplicate funding settlement across pages: {key}")
                seen.add(key)
                all_rows.append({**row, "timestamp": ts, "receive_ts": received_at})
        oldest = min(row["timestamp"] for row in page)
        if oldest < start or len(page) < page_size:
            break
        if pages >= 20:
            raise RuntimeError("Funding pagination exceeded safety page limit")
    if not all_rows:
        raise RuntimeError("No realized funding settlements returned for requested window")
    all_rows.sort(key=lambda row: row["timestamp"])
    added = store.add_funding_rates(all_rows)
    manifest = store.funding_manifest(normalized)
    expected_events = max(1, int(days * 24 / 8))
    coverage = len(all_rows) / expected_events
    return {
        "symbol": normalized, "provider": getattr(client, "name", "bitget"),
        "requested_days": days, "pages": pages, "fetched": len(all_rows),
        "added": added, "duplicates": len(all_rows) - added,
        "coverage_ratio_vs_8h_reference": round(coverage, 4),
        "first_timestamp": all_rows[0]["timestamp"].isoformat(),
        "last_timestamp": all_rows[-1]["timestamp"].isoformat(),
        "manifest": manifest,
        "warning": "Coverage ratio uses an 8-hour reference only; settlement interval can vary by contract. Missing events are not synthesized.",
    }


def capture_bitget_order_book(symbol, *, store, provider=None, depth=50):
    """Capture one read-only, exchange-timestamped top-of-book observation."""
    from atlas.market_data.bitget import BitgetMarketDataProvider
    normalized = symbol.strip().upper().replace("/", "").replace("-", "")
    client = provider or BitgetMarketDataProvider(timeout_seconds=12)
    row = client.fetch_order_book_snapshot(normalized, limit=depth)
    added = store.add_order_book_snapshot(row)
    return {**row, "added": added, "snapshot_type": "point_in_time_not_historical_reconstruction"}
