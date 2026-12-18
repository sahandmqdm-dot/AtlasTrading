from unittest.mock import MagicMock, patch

import pytest

from atlas.integrations.chartanalyzer import ChartAnalyzerClient, ServiceResult


def test_client_uses_read_only_get_requests():
    client = ChartAnalyzerClient("http://127.0.0.1:8000")
    with patch.object(client, "_get", return_value=ServiceResult(True, "online", "ok")) as get:
        result = client.health()
    assert result.ok
    get.assert_called_once_with("/api/v1/health")


def test_loopback_client_disables_system_proxies():
    with patch("atlas.integrations.chartanalyzer.build_opener") as build:
        ChartAnalyzerClient("http://127.0.0.1:8000")
    from atlas.integrations.chartanalyzer import ProxyHandler
    build.assert_called_once()
    handlers = build.call_args.args
    assert len(handlers) == 1
    assert isinstance(handlers[0], ProxyHandler)


def test_readonly_token_is_sent_only_to_protected_research_routes():
    client = ChartAnalyzerClient("http://127.0.0.1:8000", readonly_token="x" * 40)
    captured = []
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'{"status":"ok"}'
    client._opener.open = MagicMock(return_value=response)
    assert client.health().ok
    assert client.futures_overview("BTCUSDT").ok
    captured.extend(call.args[0] for call in client._opener.open.call_args_list)
    assert captured[0].get_header("Authorization") is None
    assert captured[1].get_header("Authorization") == f"Bearer {'x' * 40}"
    assert all(item.get_method() == "GET" for item in captured)


def test_short_readonly_token_is_rejected():
    with pytest.raises(ValueError):
        ChartAnalyzerClient("http://127.0.0.1:8000", readonly_token="short")


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:8000",
        "http://192.168.1.5:8000",
        "http://10.0.0.1:8000",
        "http://example.com",
        "http://user:pass@127.0.0.1:8000",
        "http://127.0.0.1:8000/path",
        "http://127.0.0.1:8000/?token=secret",
    ],
)
def test_base_url_rejects_non_loopback_or_unsafe_urls(url):
    with pytest.raises(ValueError):
        ChartAnalyzerClient(url)


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
def test_timeout_must_be_finite_positive_number(timeout):
    with pytest.raises(ValueError):
        ChartAnalyzerClient("http://127.0.0.1:8000", timeout_seconds=timeout)


def test_invalid_symbol_is_rejected_before_request():
    client = ChartAnalyzerClient("http://127.0.0.1:8000")
    with patch.object(client._opener, "open") as open_request:
        result = client.futures_overview("../admin")
    assert not result.ok
    assert result.status == "invalid_symbol"
    open_request.assert_not_called()


def test_client_has_no_order_submission_method():
    client = ChartAnalyzerClient("http://127.0.0.1:8000")
    assert not hasattr(client, "create_order")
    assert not hasattr(client, "submit_order")
