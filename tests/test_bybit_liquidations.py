import json
from datetime import UTC, datetime

import pytest

from atlas.market_data.bybit_liquidations import (
    BybitLiquidationCollector,
    parse_all_liquidation_frame,
)


def frame(symbol='BTCUSDT', rows=None):
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    if rows is None:
        rows = [
            {'T': now_ms - 2000, 's': symbol, 'S': 'Buy', 'v': '0.01', 'p': '100000'},
            {'T': now_ms - 1000, 's': symbol, 'S': 'Sell', 'v': '0.02', 'p': '100000'},
            {'T': now_ms - 500, 's': symbol, 'S': 'Sell', 'v': '0.01', 'p': '100000'},
        ]
    return json.dumps({'topic': f'allLiquidation.{symbol}', 'type': 'snapshot', 'ts': now_ms, 'data': rows})


def test_parse_all_liquidation_frame_maps_bybit_sides_to_positions():
    rows = parse_all_liquidation_frame(frame(), 'BTCUSDT')
    assert len(rows) == 3
    assert rows[0]['side'] == 'Buy'  # Bybit Buy event means a long was liquidated.
    assert rows[0]['notional'] == pytest.approx(1000)
    assert rows[1]['side'] == 'Sell'  # Bybit Sell event means a short was liquidated.


def test_rejects_wrong_topic_or_symbol():
    with pytest.raises(ValueError, match='topic'):
        parse_all_liquidation_frame(frame('ETHUSDT'), 'BTCUSDT')
    payload = json.loads(frame())
    payload['data'][0]['s'] = 'ETHUSDT'
    with pytest.raises(ValueError, match='symbol'):
        parse_all_liquidation_frame(json.dumps(payload), 'BTCUSDT')


def test_rejects_invalid_and_stale_liquidation_values():
    payload = json.loads(frame())
    payload['data'][0]['v'] = '-1'
    with pytest.raises(ValueError, match='invalid'):
        parse_all_liquidation_frame(json.dumps(payload), 'BTCUSDT')
    payload = json.loads(frame())
    payload['data'][0]['T'] = 1
    with pytest.raises(ValueError, match='stale'):
        parse_all_liquidation_frame(json.dumps(payload), 'BTCUSDT')


def test_ack_frames_do_not_disconnect_or_raise(tmp_path):
    collector = BybitLiquidationCollector('BTCUSDT', tmp_path / 'liq.sqlite3')
    collector._connected = True
    collector._on_message(None, json.dumps({'op': 'subscribe', 'success': True}))
    assert collector._last_heartbeat is not None
    assert collector.snapshot().reason == 'insufficient_liquidation_events'


def test_snapshot_is_valid_only_with_heartbeat_and_minimum_events(tmp_path):
    collector = BybitLiquidationCollector('BTCUSDT', tmp_path / 'liq.sqlite3')
    collector._connected = True
    collector._on_message(None, frame())
    snapshot = collector.snapshot(min_events=3)
    assert snapshot.valid is True
    assert snapshot.event_count == 3
    assert snapshot.long_liquidated_notional == pytest.approx(1000)
    assert snapshot.short_liquidated_notional == pytest.approx(3000)
    assert snapshot.imbalance == pytest.approx(0.5)


def test_snapshot_fails_closed_when_websocket_is_disconnected(tmp_path):
    collector = BybitLiquidationCollector('BTCUSDT', tmp_path / 'liq.sqlite3')
    collector._on_message(None, frame())
    snapshot = collector.snapshot(min_events=3)
    assert snapshot.valid is False
    assert snapshot.reason == 'websocket_disconnected'
