from datetime import UTC,datetime,timedelta
from decimal import Decimal
import pytest
from atlas.market_data.base import OHLCV
from atlas.research.ingest import ingest_bybit_linear
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.research.oos_validation import validate_oos

def candles(n=220):
    base=datetime(2026,1,1,tzinfo=UTC)
    out=[]
    for i in range(n):
        px=100+(i%24)*.02+((i//24)%2)*.1
        out.append(OHLCV(base+timedelta(minutes=15*i),Decimal(str(px)),Decimal(str(px+.2)),Decimal(str(px-.2)),Decimal(str(px)),Decimal('200'),'BTCUSDT','15m','mock'))
    return out

class MockProvider:
    def __init__(self,data):self.data=data;self.calls=[]
    def fetch_ohlcv(self,symbol,timeframe,limit):
        self.calls.append((symbol,timeframe,limit));return self.data[:limit]

def test_ingestion_is_bounded_and_idempotent(tmp_path):
    data=candles(90);provider=MockProvider(data);store=OHLCVDatasetStore(tmp_path/'history.db')
    r=ingest_bybit_linear('BTCUSDT','15m',limit=80,store=store,provider=provider)
    assert r['fetched']==80 and r['added']==80 and r['duplicate_count']==0
    r2=ingest_bybit_linear('BTCUSDT','15m',limit=80,store=store,provider=provider)
    assert r2['added']==0 and r2['duplicate_count']==80
    assert provider.calls==[('BTCUSDT','15m',80),('BTCUSDT','15m',80)]

def test_ingest_restricts_usdt_and_limit(tmp_path):
    store=OHLCVDatasetStore(tmp_path/'history.db')
    with pytest.raises(ValueError,match='USDT'):
        ingest_bybit_linear('ETHUSD','15m',store=store,provider=MockProvider([]))
    with pytest.raises(ValueError,match='1..1000'):
        ingest_bybit_linear('ETHUSDT','15m',limit=1001,store=store,provider=MockProvider([]))

def test_oos_validation_reports_nonoverlapping_folds_and_no_claim(tmp_path):
    data=candles(240)
    report=validate_oos(data,train_bars=100,test_bars=40,step_bars=40,warmup=60,bootstrap_runs=100)
    assert report['status']=='RESEARCH_ONLY'
    assert report['fold_count']==3
    assert report['assumptions']['non_overlapping_test_folds'] is True
    assert report['assumptions']['funding_sign_convention']=='positive_rate_debits_longs_credits_shorts'
    assert 'does not establish an edge' in report['warning']
    assert len(report['folds'])==3

def test_oos_rejects_overlapping_folds():
    with pytest.raises(ValueError,match='overlapping'):
        validate_oos(candles(220),train_bars=100,test_bars=40,step_bars=20,warmup=60)


def test_oos_bootstrap_supports_blocks_and_dataset_gap_diagnostics():
    data=candles(240)
    # Remove a bar to produce one interval gap in the dataset report.
    data.pop(130)
    report=validate_oos(data,train_bars=100,test_bars=40,step_bars=40,
                        warmup=60,bootstrap_runs=100,bootstrap_block_size=5)
    assert report['expectancy_ci_95']['block_size']==5
    assert report['expectancy_ci_iid_95']['block_size']==1
    assert report['dataset_diagnostics']['gap_count']>=1
    assert report['dataset_diagnostics']['missing_intervals']>=1


def test_oos_rejects_invalid_bootstrap_count():
    with pytest.raises(ValueError,match='bootstrap_runs'):
        validate_oos(candles(220),train_bars=100,test_bars=40,
                     warmup=60,bootstrap_runs=0)


def test_ingestion_skips_current_unclosed_candle(tmp_path):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal
    from atlas.market_data.base import OHLCV
    now=datetime.now(UTC)
    bucket=now.replace(minute=(now.minute//15)*15,second=0,microsecond=0)
    current=OHLCV(bucket,Decimal('100'),Decimal('101'),Decimal('99'),Decimal('100.5'),
                   Decimal('500'),'BTCUSDT','15m','mock')
    prior=OHLCV(bucket-timedelta(minutes=15),Decimal('100'),Decimal('101'),Decimal('99'),Decimal('100'),
                 Decimal('400'),'BTCUSDT','15m','mock')
    store=OHLCVDatasetStore(tmp_path/'closed.db')
    result=ingest_bybit_linear('BTCUSDT','15m',limit=2,store=store,provider=MockProvider([prior,current]))
    assert result['fetched']==2
    assert result['closed_candles']==1
    assert result['skipped_incomplete']==1
    saved=store.get_candles('BTCUSDT','15m')
    assert len(saved)==1 and saved[0].timestamp==prior.timestamp


def test_oos_rejects_duplicate_and_naive_timestamps():
    data=candles(240)
    data[2]=data[1]
    with pytest.raises(ValueError,match='Duplicate OOS candle'):
        validate_oos(data,train_bars=100,test_bars=40,warmup=60)
    data=candles(240)
    c=data[0]
    data[0]=OHLCV(c.timestamp.replace(tzinfo=None),c.open,c.high,c.low,c.close,c.volume,c.symbol,c.timeframe,c.source)
    with pytest.raises(ValueError,match='timezone-aware'):
        validate_oos(data,train_bars=100,test_bars=40,warmup=60)


def test_ingestion_uses_provider_fallback_and_normalizes_okx_symbol(tmp_path, monkeypatch):
    import atlas.research.ingest as module
    class Broken:
        name='bybit'
        def fetch_ohlcv(self,*args,**kwargs): raise RuntimeError('blocked')
    class OKXMock:
        name='okx'
        def __init__(self,timeout_seconds=8): self.calls=[]
        def fetch_ohlcv(self,symbol,timeframe,limit):
            self.calls.append((symbol,timeframe,limit))
            return [OHLCV(c.timestamp,c.open,c.high,c.low,c.close,c.volume,
                         'BTCUSDT',timeframe,'okx') for c in candles(70)[:limit]]
    class BitgetMock:
        name='bitget'
        def __init__(self,timeout_seconds=8): pass
        def fetch_ohlcv(self,*args,**kwargs): raise RuntimeError('blocked too')
    monkeypatch.setattr(module,'BybitMarketDataProvider',lambda **kwargs:Broken())
    monkeypatch.setattr(module,'OKXMarketDataProvider',OKXMock)
    monkeypatch.setattr(module,'BitgetMarketDataProvider',BitgetMock)
    store=OHLCVDatasetStore(tmp_path/'fallback.db')
    result=ingest_bybit_linear('BTCUSDT','15m',limit=65,store=store)
    assert result['provider']=='okx'
    assert result['fallback_errors']['bybit']=='blocked'
    assert result['added']>0
    assert store.manifest('BTCUSDT','15m')['count']==result['added']


def test_evidence_gate_fails_closed_for_gross_only_and_small_samples():
    from atlas.research.evidence_gate import evaluate_strategy_evidence
    report=evaluate_strategy_evidence(trade_returns_r=[1,-0.5]*10,window_returns_r=[1,-1],costs_included=False)
    assert report.status=='INSUFFICIENT_EVIDENCE'
    assert report.advisory_only and not report.cost_model_present
    assert any('cost' in reason.lower() for reason in report.reasons)


def test_evidence_gate_accepts_only_thresholds_passed_paper_research():
    from atlas.research.evidence_gate import evaluate_strategy_evidence
    report=evaluate_strategy_evidence(trade_returns_r=[1]*60+[-0.5]*40,
        window_returns_r=[1,1,1,-1],costs_included=True,min_trades=100,
        min_expectancy_r=0.1,min_profit_factor=1.2,max_drawdown_r=25,
        min_positive_windows_pct=60)
    assert report.status=='PAPER_RESEARCH_READY'
    assert report.advisory_only


def test_evidence_gate_validates_nan_and_boolean_returns():
    from atlas.research.evidence_gate import evaluate_strategy_evidence
    import pytest
    with pytest.raises(ValueError,match='finite'):
        evaluate_strategy_evidence(trade_returns_r=[float('nan')],window_returns_r=[],costs_included=True)
    with pytest.raises(ValueError,match='finite'):
        evaluate_strategy_evidence(trade_returns_r=[True],window_returns_r=[],costs_included=True)


def test_ingest_bitget_funding_history_paginates_and_is_idempotent(tmp_path):
    from atlas.research.ingest import ingest_bitget_funding_history
    class FundingMock:
        name = "bitget"
        def __init__(self): self.calls = []
        def fetch_funding_rate_history(self, symbol, *, page_size, page_no):
            self.calls.append((symbol, page_size, page_no))
            base = datetime.now(UTC) - timedelta(days=2)
            if page_no == 1:
                return [{"symbol": symbol, "timestamp": base + timedelta(hours=i),
                         "funding_rate": 0.0001 * (i + 1), "source": "bitget"}
                        for i in range(2)]
            return []
    store = OHLCVDatasetStore(tmp_path / "funding.db")
    provider = FundingMock()
    result = ingest_bitget_funding_history("BTCUSDT", days=5, store=store, provider=provider, page_size=2)
    assert result["fetched"] == 2 and result["added"] == 2
    assert provider.calls == [("BTCUSDT", 2, 1), ("BTCUSDT", 2, 2)]
    assert len(store.get_funding_rates("BTCUSDT")) == 2
