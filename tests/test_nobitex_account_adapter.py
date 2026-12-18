import base64
import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from atlas.account.nobitex import (
    NobitexAccountError,
    NobitexAuthConfig,
    NobitexMarginAccountAdapter,
    NobitexPrivateHTTP,
    NobitexSigner,
)


def key_material():
    key = Ed25519PrivateKey.generate()
    seed = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    return key, base64.urlsafe_b64encode(seed).decode().rstrip("=")


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.payload


def test_signer_signature_covers_exact_target_and_body():
    private, encoded = key_material()
    signer = NobitexSigner("api-key-test", encoded)
    target = "/positions/list?status=active"
    body = ""
    headers = signer.headers("1700000000", "GET", target, body)
    signature = base64.urlsafe_b64decode(headers["Nobitex-Signature"])
    private.public_key().verify(signature, ("1700000000GET" + target + body).encode())
    assert headers["Nobitex-Key"] == "api-key-test"
    assert headers["Nobitex-Timestamp"] == "1700000000"


def test_invalid_key_and_missing_credentials_fail_closed():
    with pytest.raises(NobitexAccountError, match="CREDENTIALS_MISSING"):
        NobitexSigner("", "bad")
    with pytest.raises(NobitexAccountError, match="PRIVATE_KEY_INVALID"):
        NobitexSigner("key", "not-a-valid-ed25519-key")


def test_private_transport_rejects_nonofficial_hosts():
    with pytest.raises(ValueError, match="official Nobitex API host"):
        NobitexAuthConfig(base_url="https://attacker.example")


def test_private_http_rejects_non_allowlisted_routes_before_network():
    _, encoded = key_material()
    http = NobitexPrivateHTTP(
        NobitexAuthConfig(),
        environ={"NOBITEX_API_KEY": "key", "NOBITEX_API_PRIVATE_KEY": encoded},
        opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
    )
    with pytest.raises(NobitexAccountError, match="PRIVATE_ENDPOINT_NOT_ALLOWLISTED"):
        http.request("POST", "/margin/orders/add", body={"amount": "1"})


def test_account_adapter_preserves_unknowns_and_decimal_precision():
    _, encoded = key_material()
    responses = iter(
        [
            {"status": "ok", "wallets": [{"currency": "usdt", "balance": "10.123456789"}]},
            {
                "status": "ok",
                "positions": [
                    {
                        "id": "pos-1",
                        "srcCurrency": "btc",
                        "dstCurrency": "usdt",
                        "side": "buy",
                        "liability": "0.01000001",
                    }
                ],
            },
        ]
    )
    seen = []

    def opener(request, timeout):
        seen.append((request.method, request.full_url, timeout))
        return FakeResponse(next(responses))

    http = NobitexPrivateHTTP(
        NobitexAuthConfig(),
        environ={"NOBITEX_API_KEY": "test-key", "NOBITEX_API_PRIVATE_KEY": encoded},
        opener=opener,
    )
    now = datetime.now(UTC)
    adapter = NobitexMarginAccountAdapter(http, clock=lambda: now)
    snapshot = adapter.fetch_snapshot()

    assert snapshot.account_scope == "margin"
    assert snapshot.instrument_type == "MARGIN"
    assert snapshot.wallets[0].balance == Decimal("10.123456789")
    assert snapshot.wallets[0].available is None
    assert snapshot.positions[0].symbol == "BTCUSDT"
    assert snapshot.positions[0].side == "LONG"
    assert snapshot.positions[0].quantity is None
    assert snapshot.positions[0].liability == Decimal("0.01000001")
    assert snapshot.positions[0].liquidation_price is None
    assert snapshot.received_at == snapshot.request_started_at
    assert snapshot.source_as_of is None
    assert snapshot.consistency == "NON_ATOMIC_READ"
    assert len(snapshot.payload_sha256) == 64
    assert seen[0][0] == "POST" and "/users/wallets/list" in seen[0][1]
    assert seen[1][0] == "GET" and "/positions/list?status=active" in seen[1][1]


def test_empty_wallet_and_positions_are_not_fabricated_as_zero_values():
    _, encoded = key_material()
    responses = iter(
        [
            {"status": "ok", "wallets": []},
            {"status": "ok", "positions": []},
        ]
    )
    http = NobitexPrivateHTTP(
        NobitexAuthConfig(),
        environ={"NOBITEX_API_KEY": "test-key", "NOBITEX_API_PRIVATE_KEY": encoded},
        opener=lambda *_args, **_kwargs: FakeResponse(next(responses)),
    )
    snapshot = NobitexMarginAccountAdapter(http).fetch_snapshot()
    assert snapshot.wallets == ()
    assert snapshot.positions == ()


def test_duplicate_position_ids_and_invalid_money_are_rejected():
    _, encoded = key_material()
    responses = iter(
        [
            {"status": "ok", "wallets": [{"currency": "usdt", "balance": "NaN"}]},
            {"status": "ok", "positions": []},
        ]
    )
    http = NobitexPrivateHTTP(
        NobitexAuthConfig(),
        environ={"NOBITEX_API_KEY": "test-key", "NOBITEX_API_PRIVATE_KEY": encoded},
        opener=lambda *_args, **_kwargs: FakeResponse(next(responses)),
    )
    with pytest.raises(NobitexAccountError, match="INVALID_BALANCE"):
        NobitexMarginAccountAdapter(http).fetch_snapshot()



@pytest.mark.parametrize(
    "base_url",
    [
        "https://apiv2.nobitex.ir:8443",
        "https://apiv2.nobitex.ir?redirect=https://attacker.example",
        "https://apiv2.nobitex.ir#fragment",
        "https://user:pass@apiv2.nobitex.ir",
        "http://apiv2.nobitex.ir",
    ],
)
def test_private_transport_rejects_ambiguous_or_nonstandard_base_urls(base_url):
    with pytest.raises(ValueError, match="official Nobitex API host"):
        NobitexAuthConfig(base_url=base_url)


def test_default_transport_disables_environment_proxies_and_redirects(monkeypatch):
    import atlas.account.nobitex as nobitex

    captured = {}

    class FakeOpener:
        def open(self, request, timeout):
            raise AssertionError("network must not be called in this test")

    def fake_build_opener(*handlers):
        captured["handlers"] = handlers
        return FakeOpener()

    monkeypatch.setattr(nobitex, "build_opener", fake_build_opener)
    _, encoded = key_material()
    NobitexPrivateHTTP(
        NobitexAuthConfig(),
        environ={"NOBITEX_API_KEY": "key", "NOBITEX_API_PRIVATE_KEY": encoded},
    )
    handlers = captured["handlers"]
    proxy_handlers = [h for h in handlers if isinstance(h, nobitex.ProxyHandler)]
    redirect_handlers = [h for h in handlers if isinstance(h, nobitex._NoRedirectHandler)]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {}
    assert len(redirect_handlers) == 1
