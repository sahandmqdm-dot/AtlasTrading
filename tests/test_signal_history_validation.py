from datetime import UTC, datetime
import sqlite3

from atlas.trading.signal_history_validation import _closed_forward_candles


def _db(tmp_path, rows):
    path = tmp_path / 'candles.db'
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE candles(symbol TEXT,timeframe TEXT,timestamp TEXT,high TEXT,low TEXT,close TEXT,source TEXT)')
        c.executemany('INSERT INTO candles VALUES(?,?,?,?,?,?,?)', rows)
    return path


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


def test_uses_only_contiguous_fully_closed_future_candles(tmp_path):
    start = 1_800_000_000_000
    rows = [('BTCUSDT', '15m', _iso(start + i * 900_000), '110', '90', '100', 'bitget') for i in range(1, 4)]
    db = _db(tmp_path, rows)
    signal = {'symbol': 'BTCUSDT', 'timeframe': '15m', 'signal_ts': start}
    candles, reason, source = _closed_forward_candles(db, signal, horizon=3, now_ms=start + 4 * 900_000)
    assert reason is None and source == 'bitget'
    assert [x['timestamp_ms'] for x in candles] == [start + i * 900_000 for i in range(1, 4)]


def test_rejects_gaps_and_mixed_sources(tmp_path):
    start = 1_800_000_000_000
    rows = [
        ('BTCUSDT', '15m', _iso(start + 900_000), '110', '90', '100', 'bitget'),
        ('BTCUSDT', '15m', _iso(start + 2 * 900_000), '110', '90', '100', 'bybit'),
        ('BTCUSDT', '15m', _iso(start + 3 * 900_000), '110', '90', '100', 'bitget'),
    ]
    db = _db(tmp_path, rows)
    signal = {'symbol': 'BTCUSDT', 'timeframe': '15m', 'signal_ts': start}
    _, reason, _ = _closed_forward_candles(db, signal, horizon=3, now_ms=start + 4 * 900_000)
    assert reason == 'mixed_candle_sources'


def test_rejects_forming_future_candle(tmp_path):
    start = 1_800_000_000_000
    rows = [('BTCUSDT', '15m', _iso(start + i * 900_000), '110', '90', '100', 'bitget') for i in range(1, 3)]
    db = _db(tmp_path, rows)
    signal = {'symbol': 'BTCUSDT', 'timeframe': '15m', 'signal_ts': start}
    _, reason, _ = _closed_forward_candles(db, signal, horizon=2, now_ms=start + 2 * 900_000 + 1)
    assert reason == 'forward_candle_not_closed'
