import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from atlas.research.slippage_calibration import build_depth_impact_report


def _db(path, *, snapshots=3, drop_ask_level=None):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with sqlite3.connect(path) as db:
        db.executescript('''
        CREATE TABLE futures_l2_snapshot_metadata(
            symbol TEXT,exchange_ts TEXT,receive_ts TEXT,source TEXT,processing_ts TEXT,
            snapshot_mode TEXT,sequence_quality TEXT,exchange_age_seconds REAL,
            market_scope TEXT,execution_authorized INTEGER,
            PRIMARY KEY(symbol,exchange_ts,source));
        CREATE TABLE order_book_snapshots(
            symbol TEXT,timestamp TEXT,best_bid TEXT,best_ask TEXT,bid_size TEXT,ask_size TEXT,
            mid_price TEXT,spread_bps TEXT,source TEXT,PRIMARY KEY(symbol,timestamp,source));
        CREATE TABLE order_book_levels(
            symbol TEXT,timestamp TEXT,source TEXT,side TEXT,level INTEGER,price TEXT,quantity TEXT,
            PRIMARY KEY(symbol,timestamp,source,side,level));
        ''')
        for i in range(snapshots):
            ts = start + timedelta(minutes=i)
            stamp = ts.isoformat()
            db.execute('INSERT INTO futures_l2_snapshot_metadata VALUES(?,?,?,?,?,?,?,?,?,?)',
                ('BTCUSDT',stamp,(ts+timedelta(milliseconds=100)).isoformat(),'bitget_linear_ws',
                 (ts+timedelta(milliseconds=110)).isoformat(),'WS_SNAPSHOT','SEQUENCE_CONTIGUOUS',.1,
                 'FUTURES_LINEAR_USDT_PERPETUAL',1))
            db.execute('INSERT INTO order_book_snapshots VALUES(?,?,?,?,?,?,?,?,?)',
                ('BTCUSDT',stamp,'99.9','100.1','10','10','100','20','bitget_linear_ws'))
            for side, base in (('bid',99.9),('ask',100.1)):
                for level in range(10):
                    if drop_ask_level == level and side == 'ask':
                        continue
                    price = base-level*.01 if side == 'bid' else base+level*.01
                    db.execute('INSERT INTO order_book_levels VALUES(?,?,?,?,?,?,?)',
                        ('BTCUSDT',stamp,'bitget_linear_ws',side,level,str(price),'10'))
    return start + timedelta(minutes=snapshots)


def _build(path, now, **kwargs):
    return build_depth_impact_report(path,['BTCUSDT'],venue_id='bitget',
        l2_source='bitget_linear_ws',now=now,minimum_samples_for_characterization=1,
        notionals_usdt=(100,500),**kwargs)


def test_depth_impact_report_is_read_only_and_marks_not_calibrated(tmp_path):
    path=tmp_path/'research.sqlite'
    now=_db(path)
    before=path.stat().st_size
    report=_build(path,now)
    after=path.stat().st_size
    row=report['symbols'][0]
    assert report['status']=='CHARACTERIZATION_ONLY'
    assert report['realized_slippage_calibrated'] is False
    assert row['accepted_sample_count']==3
    assert row['sample_span_hours'] > 0
    assert row['sample_density'] == 1.0
    assert row['notional_impact'][0]['buy_fill_rate']==1.0
    assert row['notional_impact'][0]['buy_p50_impact_bps'] > 0
    assert 'NO_ACTUAL_EXECUTION_FILLS_FOR_REALIZED_SLIPPAGE_CALIBRATION' in row['reasons']
    assert before==after


def test_depth_impact_rejects_bad_ladder_projection(tmp_path):
    path=tmp_path/'research.sqlite'
    now=_db(path,drop_ask_level=9)
    row=_build(path,now)['symbols'][0]
    assert row['accepted_sample_count']==0
    assert row['rejected_samples']['missing_depth']==3


def test_depth_impact_rejects_cross_venue_source(tmp_path):
    path=tmp_path/'research.sqlite'
    now=_db(path)
    with pytest.raises(ValueError,match='namespaced'):
        build_depth_impact_report(path,['BTCUSDT'],venue_id='bybit',
            l2_source='bitget_linear_ws',now=now)


def test_depth_impact_reports_unfilled_notional_without_extrapolation(tmp_path):
    path=tmp_path/'research.sqlite'
    now=_db(path)
    report=build_depth_impact_report(path,['BTCUSDT'],venue_id='bitget',
        l2_source='bitget_linear_ws',now=now,minimum_samples_for_characterization=1,
        notionals_usdt=(100000,),per_level_participation=.1)
    size=report['symbols'][0]['notional_impact'][0]
    assert size['buy_fill_rate']==0
    assert size['buy_p95_impact_bps'] is None


def test_depth_impact_fingerprint_is_stable_for_same_evidence(tmp_path):
    path=tmp_path/'research.sqlite'
    now=_db(path)
    first=_build(path,now)
    second=_build(path,now)
    assert first['manifest_fingerprint']==second['manifest_fingerprint']
