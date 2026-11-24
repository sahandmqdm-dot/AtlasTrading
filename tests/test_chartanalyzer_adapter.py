from unittest.mock import patch

from atlas.integrations.chartanalyzer import ChartAnalyzerClient, ServiceResult


def test_client_uses_read_only_get_requests():
    client = ChartAnalyzerClient("http://127.0.0.1:8000")
    with patch.object(client, "_get", return_value=ServiceResult(True, "online", "ok")) as get:
        result = client.health()
    assert result.ok
    get.assert_called_once_with("/api/v1/health")


def test_invalid_symbol_is_rejected_before_request():
    client = ChartAnalyzerClient("http://127.0.0.1:8000")
    with patch.object(client, "_get") as get:
        result = client.futures_overview("../admin")
    assert not result.ok
    assert result.status == "invalid_symbol"
    get.assert_not_called()


def test_client_has_no_order_submission_method():
    client = ChartAnalyzerClient("http://127.0.0.1:8000")
    assert not hasattr(client, "create_order")
    assert not hasattr(client, "submit_order")
