import hashlib
import hmac
import json
from unittest.mock import patch
from urllib.request import Request

import pytest

from atlas.execution.bybit_demo import (
    DEMO_BASE_URL, TESTNET_BASE_URL, MAX_ORDER_NOTIONAL_USDT, BybitDemoClient, BybitTestnetClient,
)


def client():
    return BybitDemoClient('demo-key', 'demo-secret')


def test_demo_host_is_fixed_and_signed_post_body_is_compact():
    c = client()
    with patch('atlas.execution.bybit_demo.urlopen') as open_url:
        open_url.return_value.__enter__.return_value.read.return_value = b'{"retCode":0,"result":{"orderId":"abc"}}'
        result = c.place_post_only_limit(symbol='BTCUSDT', side='Buy', quantity='0.0001',
                                         price='50000', order_link_id='atlas-test-001')
    req = open_url.call_args.args[0]
    assert isinstance(req, Request)
    assert req.full_url.startswith(DEMO_BASE_URL + '/v5/order/create')
    assert 'api.bybit.com' not in req.full_url.replace('api-demo.bybit.com', '')
    body = json.loads(req.data)
    assert body['timeInForce'] == 'PostOnly'
    assert body['category'] == 'linear'
    assert result['orderId'] == 'abc'
    timestamp = req.get_header('X-bapi-timestamp')
    recv_window = req.get_header('X-bapi-recv-window')
    expected = hmac.new(b'demo-secret', (timestamp + 'demo-key' + recv_window + req.data.decode()).encode(), hashlib.sha256).hexdigest()
    assert req.get_header('X-bapi-sign') == expected


def test_rejects_live_host_override_and_non_allowlisted_endpoint():
    c = client()
    assert c.base_url == DEMO_BASE_URL
    with pytest.raises(ValueError, match='endpoint is not enabled'):
        c._signed_request('POST', '/v5/order/create-batch', body={})


@pytest.mark.parametrize('qty,price', [('0.001', '30000'), ('1', '26'), ('NaN', '1'), ('0', '1')])
def test_order_caps_and_invalid_decimal_inputs(qty, price):
    with pytest.raises(ValueError):
        client().place_post_only_limit(symbol='BTCUSDT', side='Buy', quantity=qty,
                                       price=price, order_link_id='atlas-test-002')


def test_rejects_non_crypto_or_non_usdt_and_bad_order_link_id():
    c = client()
    with pytest.raises(ValueError):
        c.place_post_only_limit(symbol='BTCUSD', side='Buy', quantity='0.0001', price='50000', order_link_id='x')
    with pytest.raises(ValueError):
        c.place_post_only_limit(symbol='BTCUSDT', side='Buy', quantity='0.0001', price='50000', order_link_id='bad id')


def test_missing_credentials_fail_closed(monkeypatch):
    monkeypatch.delenv('BYBIT_DEMO_API_KEY', raising=False)
    monkeypatch.delenv('BYBIT_DEMO_API_SECRET', raising=False)
    with pytest.raises(ValueError, match='BYBIT_DEMO_API_KEY'):
        BybitDemoClient()


def test_testnet_client_uses_distinct_fixed_host_and_credentials(monkeypatch):
    monkeypatch.setenv('BYBIT_TESTNET_API_KEY', 'test-key')
    monkeypatch.setenv('BYBIT_TESTNET_API_SECRET', 'test-secret')
    c = BybitTestnetClient()
    assert c.base_url == TESTNET_BASE_URL
    assert c.base_url != DEMO_BASE_URL
    with pytest.raises(AttributeError):
        c.base_url = 'https://api.bybit.com'
