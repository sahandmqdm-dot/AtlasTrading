import json
from io import BytesIO

import pytest

from atlas.treasury import ramzinex_wallet as wallet


class FakeResponse:
    status = 200
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, size=-1): return self.payload[:size]


def test_wallet_snapshot_authenticates_and_reads_only_balance_summary(monkeypatch):
    wallet._TOKEN_CACHE.clear()
    calls = []
    responses = [
        {"status": 0, "data": {"token": "temporary-bearer"}},
        {"status": 0, "data": [
            {"currency_id": 2, "total_nr": "4.500000", "in_order_nr": "1.25"},
            {"currency_id": 3, "total_nr": "0", "in_order_nr": "0"},
        ]},
        {"status": 0, "data": [
            {"id": 2, "symbol": "USDT", "name": "Tether", "persian_name": "تتر"},
            {"id": 3, "symbol": "BTC", "name": "Bitcoin", "persian_name": "بیت‌کوین"},
        ]},
    ]
    def fake_urlopen(request, timeout):
        calls.append({"url": request.full_url, "method": request.method,
                      "headers": {k.lower(): v for k, v in request.header_items()},
                      "body": request.data, "timeout": timeout})
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr(wallet, "urlopen", fake_urlopen)

    report = wallet.fetch_wallet_snapshot("api-key-value", "api-secret-value")

    assert report["connected"] is True
    assert report["status"] == "CONNECTED"
    assert report["read_only"] is True
    assert report["live_trading_enabled"] is False
    assert report["wallet_asset_count"] == 1
    assert report["wallet_assets"][0]["symbol"] == "USDT"
    assert report["wallet_assets"][0]["total"] == "4.500000"
    assert report["wallet_assets"][0]["locked"] == "1.25"
    assert report["wallet_assets"][0]["available"] == "3.250000"
    assert calls[0]["method"] == "POST"
    assert calls[0]["url"].endswith("/auth/api_key/getToken")
    assert calls[1]["method"] == "GET"
    assert calls[1]["url"].endswith("/users/me/funds/summaryDesktop")
    assert calls[1]["headers"]["authorization2"] == "Bearer temporary-bearer"
    assert calls[1]["headers"]["x-api-key"] == "api-key-value"
    assert all("orders" not in call["url"] and "withdraw" not in call["url"] for call in calls)
    assert "api-secret-value" not in json.dumps(report)
    assert "temporary-bearer" not in json.dumps(report)


def test_wallet_snapshot_fails_closed_when_locked_exceeds_total(monkeypatch):
    wallet._TOKEN_CACHE.clear()
    responses = [
        {"status": 0, "data": {"token": "temporary-bearer"}},
        {"status": 0, "data": [{"currency_id": 2, "total_nr": "1", "in_order_nr": "2"}]},
        {"status": 0, "data": [{"id": 2, "symbol": "USDT", "name": "Tether"}]},
    ]
    monkeypatch.setattr(wallet, "urlopen", lambda *a, **k: FakeResponse(responses.pop(0)))
    with pytest.raises(wallet.RamzinexWalletError, match="locked balance exceeds"):
        wallet.fetch_wallet_snapshot("api-key-value", "api-secret-value")


def test_wallet_snapshot_rejects_bad_api_status_without_leaking_response(monkeypatch):
    wallet._TOKEN_CACHE.clear()
    monkeypatch.setattr(wallet, "urlopen", lambda *a, **k: FakeResponse({"status": 401, "data": {"secret": "do-not-leak"}}))
    with pytest.raises(wallet.RamzinexWalletError) as error:
        wallet.fetch_wallet_snapshot("api-key-value", "api-secret-value")
    assert "do-not-leak" not in str(error.value)
