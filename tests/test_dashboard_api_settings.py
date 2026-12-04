import pytest
from pathlib import Path
import json
from http.client import HTTPConnection
from threading import Thread
from http.server import ThreadingHTTPServer

import mobile_server
from mobile_server import Handler


def _mock_ai_vault(monkeypatch, captured):
    monkeypatch.setattr(mobile_server, "_load_exchange_vault", lambda password, create=False: ({}, b"0123456789abcdef"))
    monkeypatch.setattr(mobile_server, "_save_exchange_vault", lambda credentials, password, salt: captured.update(credentials))
    monkeypatch.setattr(mobile_server, "_read_ai_vault_metadata", lambda: {})
    monkeypatch.setattr(mobile_server, "_write_ai_vault_metadata", lambda metadata: None)
    monkeypatch.setattr(mobile_server, "_remove_env_keys", lambda keys: None)

def test_env_writer_preserves_other_values_and_sets_private_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    env = tmp_path / ".env"
    env.write_text("# keep comment\nAPP_ENV=development\nGEMINI_MODEL=old\n", encoding="utf-8")
    mobile_server._write_env_values({"GEMINI_MODEL": "gemini-flash", "AI_ENABLED": "false"})
    text = env.read_text(encoding="utf-8")
    assert "# keep comment" in text
    assert "APP_ENV=development" in text
    assert "GEMINI_MODEL=gemini-flash" in text
    assert "AI_ENABLED=false" in text
    assert env.stat().st_mode & 0o777 == 0o600

def test_settings_status_never_returns_api_key(monkeypatch, tmp_path):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    (tmp_path / ".env").write_text("GEMINI_API_KEY=secret-value-that-must-not-leak\nGEMINI_MODEL=gemini-flash\nAI_ENABLED=false\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_SETTINGS_PASSWORD", "a-very-long-local-password")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        conn.request("GET", "/api/settings/status")
        response = conn.getresponse()
        payload = response.read().decode()
        assert response.status == 200
        assert "secret-value" not in payload
        data = json.loads(payload)
        assert data["configured"] is True
        assert data["legacy_plaintext_configured"] is True
        assert data["legacy_plaintext_providers"] == ["gemini"]
    finally:
        server.shutdown()
        server.server_close()

def test_settings_post_saves_without_user_password(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        # The real encrypted-vault path performs PBKDF2-HMAC with 600k
        # iterations; allow slower Android/Termux CPUs to finish the request.
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        body = json.dumps({"api_key": "a" * 32, "model": "gemini-flash"})
        conn.request("POST", "/api/settings/gemini", body=body, headers={
            "Origin": f"http://127.0.0.1:{server.server_port}",
            "Host": f"127.0.0.1:{server.server_port}",
            "Content-Type": "application/json",
        })
        response = conn.getresponse()
        data = json.loads(response.read())
        assert response.status == 200
        assert data["ai_enabled"] is False
        assert data["configured"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_settings_post_saves_key_without_returning_it(monkeypatch):
    saved = {}
    vault_saved = {}
    _mock_ai_vault(monkeypatch, vault_saved)
    monkeypatch.setenv("ATLAS_SETTINGS_PASSWORD", "a-very-long-local-password")
    monkeypatch.setattr(mobile_server, "_write_env_values", lambda values: saved.update(values))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = json.dumps({"api_key": "k" * 40, "model": "gemini-flash-free", "vault_password": "vault-password-long-enough"})
        conn.request("POST", "/api/settings/gemini", body=body, headers={
            "Origin": f"http://127.0.0.1:{server.server_port}",
            "X-Atlas-Settings-Password": "a-very-long-local-password",
            "Content-Type": "application/json",
        })
        response = conn.getresponse()
        response_text = response.read().decode()
        assert response.status == 200
        assert "k" * 40 not in response_text
        assert vault_saved["ai:gemini"]["api_key"] == "k" * 40
        assert "GEMINI_API_KEY" not in saved
        assert saved["AI_ENABLED"] == "false"
        assert saved["AI_PROVIDER"] == "none"
        assert saved["ATLAS_AI_API_PREFERENCE"] == "gemini"
        assert saved["ATLAS_FUTURES_API_PREFERENCE"] == "auto"
    finally:
        server.shutdown()
        server.server_close()


def test_futures_api_preference_controls_primary_and_keeps_failover(monkeypatch):
    assert mobile_server._ordered_futures_provider_names("okx") == ["okx", "bitget", "bybit"]
    assert mobile_server._ordered_futures_provider_names("bybit") == ["bybit", "bitget", "okx"]
    assert mobile_server._ordered_futures_provider_names("auto") == ["bitget", "okx", "bybit"]
    assert mobile_server._ordered_futures_provider_names("unsupported") == ["bitget", "okx", "bybit"]


def test_ai_provider_connection_check_validates_model_without_exposing_key(monkeypatch):
    class FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size=-1):
            return json.dumps({"data": [{"id": "gpt-4.1-mini"}]}).encode()
    captured = {}
    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["authorization"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        return FakeResponse()
    monkeypatch.setattr(mobile_server.urllib.request, "urlopen", fake_urlopen)
    result = mobile_server._test_ai_provider_connection("openai", "sk-" + "x" * 40, "gpt-4.1-mini")
    assert result["ok"] is True
    assert result["provider"] == "openai"
    assert "sk-" not in json.dumps(result)
    assert captured["url"] == "https://api.openai.com/v1/models"
    assert captured["timeout"] <= 8


def test_ai_provider_connection_rejects_unlisted_model(monkeypatch):
    class FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size=-1): return json.dumps({"data": [{"id": "claude-3-haiku"}]}).encode()
    monkeypatch.setattr(mobile_server.urllib.request, "urlopen", lambda *a, **k: FakeResponse())
    result = mobile_server._test_ai_provider_connection("anthropic", "a" * 40, "claude-not-enabled")
    assert result["ok"] is False
    assert "not listed" in result["message"]


def test_ai_provider_connection_rejects_unknown_provider():
    try:
        mobile_server._test_ai_provider_connection("unknown", "a" * 40, "model")
    except ValueError as exc:
        assert "Unsupported" in str(exc)
    else:
        raise AssertionError("unknown provider must fail closed")


def test_settings_post_saves_selected_openai_key_but_keeps_ai_disabled(monkeypatch):
    saved = {}
    vault_saved = {}
    _mock_ai_vault(monkeypatch, vault_saved)
    monkeypatch.setenv("ATLAS_SETTINGS_PASSWORD", "a-very-long-local-password")
    monkeypatch.setattr(mobile_server, "_write_env_values", lambda values: saved.update(values))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = json.dumps({"api_key": "sk-" + "x" * 40, "model": "gpt-4.1-mini",
                           "ai_provider": "openai", "futures_api_preference": "okx", "vault_password": "vault-password-long-enough"})
        conn.request("POST", "/api/settings/gemini", body=body, headers={
            "Origin": f"http://127.0.0.1:{server.server_port}",
            "Host": f"127.0.0.1:{server.server_port}",
            "X-Atlas-Settings-Password": "a-very-long-local-password",
            "Content-Type": "application/json",
        })
        response = conn.getresponse()
        payload = response.read().decode()
        assert response.status == 200
        assert "sk-" not in payload
        assert vault_saved["ai:openai"]["api_key"] == "sk-" + "x" * 40
        assert "OPENAI_API_KEY" not in saved
        assert saved["OPENAI_MODEL"] == "gpt-4.1-mini"
        assert saved["AI_PROVIDER"] == "none"
        assert saved["AI_ENABLED"] == "false"
        assert saved["ATLAS_AI_API_PREFERENCE"] == "openai"
        assert saved["ATLAS_FUTURES_API_PREFERENCE"] == "okx"
    finally:
        server.shutdown()
        server.server_close()


def test_settings_connection_test_route_is_password_and_origin_protected(monkeypatch):
    monkeypatch.setenv("ATLAS_SETTINGS_PASSWORD", "a-very-long-local-password")
    monkeypatch.setattr(mobile_server, "_test_ai_provider_connection",
                        lambda provider, api_key, model: {"ok": True, "provider": provider,
                                                          "model": model, "message": "verified"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = json.dumps({"provider": "anthropic", "api_key": "a" * 40,
                           "model": "claude-sonnet-4-5"})
        conn.request("POST", "/api/settings/test", body=body, headers={
            "Origin": f"http://127.0.0.1:{server.server_port}",
            "Host": f"127.0.0.1:{server.server_port}",
            "X-Atlas-Settings-Password": "a-very-long-local-password",
            "Content-Type": "application/json",
        })
        response = conn.getresponse()
        payload = response.read().decode()
        assert response.status == 200
        assert json.loads(payload)["ok"] is True
        assert "a" * 40 not in payload
    finally:
        server.shutdown()
        server.server_close()



def test_exchange_vault_encrypts_credentials_and_rejects_wrong_password(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    credentials = {"bitget": {"api_key": "public-key-id", "api_secret": "very-secret-value",
                              "api_passphrase": "phrase-secret"}}
    salt = b"0123456789abcdef"
    mobile_server._save_exchange_vault(credentials, "correct horse battery staple", salt)
    vault_path, meta_path = mobile_server._exchange_vault_paths()
    raw = vault_path.read_text()
    assert "very-secret-value" not in raw
    assert "phrase-secret" not in raw
    restored, restored_salt = mobile_server._load_exchange_vault("correct horse battery staple")
    assert restored == credentials
    assert restored_salt == salt
    with pytest.raises(ValueError, match="incorrect"):
        mobile_server._load_exchange_vault("wrong password value")
    assert vault_path.stat().st_mode & 0o777 == 0o600


def test_exchange_credentials_save_and_delete_are_encrypted(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    result = mobile_server._handle_exchange_credentials("/api/settings/exchanges", {
        "action": "save", "exchange": "bybit", "api_key": "key-id-123456",
        "api_secret": "s" * 32, "api_passphrase": "",
        "vault_password": "vault-password-long-enough",
    })
    assert result["ok"] is True
    vault_path, meta_path = mobile_server._exchange_vault_paths()
    assert "key-id-123456" not in vault_path.read_text()
    assert mobile_server._read_exchange_metadata()["bybit"]["configured"] is True
    result = mobile_server._handle_exchange_credentials("/api/settings/exchanges", {
        "action": "delete", "exchange": "bybit", "vault_password": "vault-password-long-enough",
    })
    assert result["ok"] is True
    assert not vault_path.exists()
    assert "bybit" not in mobile_server._read_exchange_metadata()


def test_exchange_readonly_auth_uses_signed_bybit_endpoint_and_never_returns_account_data(monkeypatch):
    captured = {}
    class FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size=-1): return json.dumps({"retCode": 0, "result": {"list": [{"totalEquity": "12345"}]}}).encode()
    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["timeout"] = timeout
        return FakeResponse()
    monkeypatch.setattr(mobile_server.urllib.request, "urlopen", fake_urlopen)
    result = mobile_server._exchange_readonly_test("bybit", "key-id-123456", "s" * 32)
    assert result["ok"] is True
    assert "12345" not in json.dumps(result)
    assert "/v5/account/wallet-balance?accountType=UNIFIED" in captured["url"]
    assert "x-bapi-sign" in {key.lower() for key in captured["headers"]}
    assert captured["timeout"] <= 8


def test_nobitex_auth_test_remains_disabled_without_verified_private_contract(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("must not call an unverified private endpoint")
    monkeypatch.setattr(mobile_server.urllib.request, "urlopen", forbidden)
    result = mobile_server._exchange_readonly_test("nobitex", "token-value-123", "secret-value-123456")
    assert result["ok"] is False
    assert "verification is disabled" in result["message"]
    assert mobile_server._EXCHANGE_CREDENTIALS["ramzinex"]["testable"] is True


def test_ramzinex_readonly_test_verifies_wallet_without_returning_balances(monkeypatch):
    from atlas.treasury import ramzinex_wallet
    monkeypatch.setattr(ramzinex_wallet, "fetch_wallet_snapshot", lambda *a, **k: {
        "wallet_asset_count": 3, "wallet_assets": [{"symbol": "USDT", "total": "secret-balance"}]
    })
    result = mobile_server._exchange_readonly_test("ramzinex", "key-id-123456", "s" * 32)
    assert result["ok"] is True
    assert result["read_only"] is True
    assert result["wallet_asset_count"] == 3
    assert "secret-balance" not in json.dumps(result)
    assert mobile_server._EXCHANGE_CREDENTIALS["ramzinex"]["testable"] is True


def test_ramzinex_readonly_verification_preserves_saved_at_timestamp(monkeypatch):
    from atlas.treasury import ramzinex_wallet
    metadata = {"ramzinex": {"configured": True, "updated_at": "saved-at-original", "verification": "not tested"}}
    written = {}
    monkeypatch.setattr(mobile_server, "_local_vault_secret", lambda: "device-local-vault-key")
    monkeypatch.setattr(mobile_server, "_load_exchange_vault",
                        lambda password: ({"ramzinex": {"api_key": "key", "api_secret": "secret"}}, b"0123456789abcdef"))
    monkeypatch.setattr(mobile_server, "_read_exchange_metadata", lambda: metadata)
    monkeypatch.setattr(mobile_server, "_write_exchange_metadata", lambda value: written.update(value))
    monkeypatch.setattr(ramzinex_wallet, "fetch_wallet_snapshot", lambda *a, **k: {"wallet_asset_count": 1})
    result = mobile_server._handle_exchange_credentials("/api/settings/exchanges/test", {
        "exchange": "ramzinex", "api_key": "key-id-123456", "api_secret": "s" * 32
    })
    assert result["ok"] is True
    assert written["ramzinex"]["updated_at"] == "saved-at-original"
    assert written["ramzinex"]["verification"] == "read_only_verified"
    assert written["ramzinex"]["verified_at"]


def test_treasury_http_route_returns_readonly_ramzinex_wallet_assets(monkeypatch):
    from atlas.treasury import ramzinex_wallet
    monkeypatch.setattr(mobile_server, "_read_exchange_metadata", lambda: {"ramzinex": {"configured": True}})
    monkeypatch.setattr(mobile_server, "_local_vault_secret", lambda: "device-local-vault-key")
    monkeypatch.setattr(mobile_server, "_load_exchange_vault",
                        lambda password: ({"ramzinex": {"api_key": "key", "api_secret": "secret"}}, b"0123456789abcdef"))
    monkeypatch.setattr(mobile_server, "_write_exchange_metadata", lambda metadata: None)
    monkeypatch.setattr(ramzinex_wallet, "fetch_wallet_snapshot", lambda *a, **k: {
        "connected": True, "exchange": "Ramzinex", "wallet_assets": [
            {"symbol": "IRR", "total": "1000000", "available": "900000", "locked": "100000"}
        ], "live_trading_enabled": False, "read_only": True
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True); worker.start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        conn.request("GET", "/api/treasury")
        response = conn.getresponse(); payload = response.read().decode()
        assert response.status == 200
        data = json.loads(payload)
        assert data["connected"] is True
        assert data["wallet_assets"][0]["symbol"] == "IRR"
        assert data["read_only"] is True and data["live_trading_enabled"] is False
        assert "secret" not in payload
    finally:
        server.shutdown(); server.server_close()


def test_exchange_credentials_validation_rejects_missing_required_passphrase(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    with pytest.raises(ValueError, match="passphrase"):
        mobile_server._handle_exchange_credentials("/api/settings/exchanges", {
            "action": "save", "exchange": "okx", "api_key": "key-id-123456",
            "api_secret": "s" * 32, "api_passphrase": "",
            "vault_password": "vault-password-long-enough",
        })


def test_exchange_vault_detects_ciphertext_tampering(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    mobile_server._save_exchange_vault({"okx": {"api_key": "key-id-123456"}},
                                       "vault-password-long-enough", b"0123456789abcdef")
    vault_path, _ = mobile_server._exchange_vault_paths()
    payload = json.loads(vault_path.read_text())
    payload["ciphertext"] = payload["ciphertext"][:-4] + "AAAA"
    vault_path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="incorrect or encrypted vault is damaged"):
        mobile_server._load_exchange_vault("vault-password-long-enough")


def test_exchange_metadata_never_contains_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    metadata = {"okx": {"configured": True, "updated_at": "2026-12-02T00:00:00Z",
                         "verification": "not tested"}}
    mobile_server._write_exchange_metadata(metadata)
    _, meta_path = mobile_server._exchange_vault_paths()
    raw = meta_path.read_text()
    assert "api_key" not in raw and "api_secret" not in raw
    assert mobile_server._read_exchange_metadata() == metadata


def test_exchange_readonly_auth_uses_bitget_signed_accounts_endpoint(monkeypatch):
    captured = {}
    class FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size=-1): return json.dumps({"code": "00000", "data": []}).encode()
    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        return FakeResponse()
    monkeypatch.setattr(mobile_server.urllib.request, "urlopen", fake_urlopen)
    result = mobile_server._exchange_readonly_test("bitget", "key-id-123456", "s" * 32, "p" * 12)
    assert result["ok"] is True
    assert "/api/v2/mix/account/accounts?productType=USDT-FUTURES" in captured["url"]
    assert all(k in captured["headers"] for k in ("access-key", "access-sign", "access-timestamp", "access-passphrase"))


def test_exchange_readonly_auth_uses_okx_signed_account_endpoint(monkeypatch):
    captured = {}
    class FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size=-1): return json.dumps({"code": "0", "data": []}).encode()
    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        return FakeResponse()
    monkeypatch.setattr(mobile_server.urllib.request, "urlopen", fake_urlopen)
    result = mobile_server._exchange_readonly_test("okx", "key-id-123456", "s" * 32, "p" * 12)
    assert result["ok"] is True
    assert captured["url"].endswith("/api/v5/account/balance")
    assert all(k in captured["headers"] for k in ("ok-access-key", "ok-access-sign", "ok-access-timestamp", "ok-access-passphrase"))


def test_exchange_metadata_status_is_non_secret_and_exposes_only_configured_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    mobile_server._write_exchange_metadata({"bitget": {"configured": True, "updated_at": "2026-12-02T00:00:00Z", "verification": "not tested"}})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        conn.request("GET", "/api/settings/status")
        response = conn.getresponse(); payload = response.read().decode()
        assert response.status == 200
        data = json.loads(payload)
        assert data["exchange_credentials"]["bitget"]["configured"] is True
        assert "api_key" not in payload and "api_secret" not in payload
    finally:
        server.shutdown(); server.server_close()


def test_sensitive_settings_reject_remote_lan_clients(monkeypatch):
    from types import SimpleNamespace
    handler = object.__new__(Handler)
    handler.client_address = ("192.168.1.50", 54000)
    handler.server = SimpleNamespace(server_address=("192.168.1.103", 8765))
    assert handler._is_local_device_request() is False
    handler.client_address = ("192.168.1.103", 54000)
    assert handler._is_local_device_request() is True
    handler.client_address = ("127.0.0.1", 54000)
    assert handler._is_local_device_request() is True


def test_legacy_ai_key_migration_encrypts_before_removing_plaintext(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    (tmp_path / ".env").write_text("GEMINI_API_KEY=" + "g" * 40 + "\nGEMINI_MODEL=gemini-2.5-flash\nOPENAI_API_KEY=" + "o" * 40 + "\nOPENAI_MODEL=gpt-4.1-mini\nAI_ENABLED=true\n", encoding="utf-8")
    captured = {}
    monkeypatch.setattr(mobile_server, "_load_exchange_vault", lambda password, create=False: ({"bybit": {"api_key": "preserve"}}, b"0123456789abcdef"))
    monkeypatch.setattr(mobile_server, "_save_exchange_vault", lambda credentials, password, salt: captured.update(credentials))
    monkeypatch.setattr(mobile_server, "_read_ai_vault_metadata", lambda: {})
    monkeypatch.setattr(mobile_server, "_write_ai_vault_metadata", lambda metadata: captured.update({"metadata": metadata}))
    result = mobile_server._handle_ai_settings({"action": "migrate", "vault_password": "vault-password-long-enough"})
    env = (tmp_path / ".env").read_text(encoding="utf-8")
    assert result["migrated"] == ["gemini", "openai"]
    assert captured["ai:gemini"]["api_key"] == "g" * 40
    assert captured["ai:openai"]["api_key"] == "o" * 40
    assert captured["bybit"]["api_key"] == "preserve"
    assert "API_KEY" not in env and "g" * 40 not in env and "o" * 40 not in env
    assert "GEMINI_MODEL=gemini-2.5-flash" in env and "OPENAI_MODEL=gpt-4.1-mini" in env
    assert "AI_ENABLED=false" in env


def test_legacy_ai_migration_failure_keeps_plaintext_source_intact(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    value = "g" * 40
    env_path = tmp_path / ".env"
    env_path.write_text("GEMINI_API_KEY=" + value + "\nGEMINI_MODEL=gemini-2.5-flash\n", encoding="utf-8")
    monkeypatch.setattr(mobile_server, "_load_exchange_vault", lambda *a, **k: (_ for _ in ()).throw(ValueError("Vault password is incorrect")))
    with pytest.raises(ValueError, match="incorrect"):
        mobile_server._handle_ai_settings({"action": "migrate", "vault_password": "wrong-password-long-enough"})
    assert value in env_path.read_text(encoding="utf-8")
