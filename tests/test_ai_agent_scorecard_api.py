"""Local HTTP contract tests for the advisory prediction scorecard endpoint."""
from __future__ import annotations
import json
import threading
from urllib.request import urlopen
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer

import mobile_server
import atlas.ai.prediction_journal as prediction_journal


def _request(server, path):
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=3) as response:
            return response.status, json.loads(response.read().decode())
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def test_scorecard_endpoint_is_read_only_and_returns_json_schema(monkeypatch, tmp_path):
    monkeypatch.setattr(prediction_journal, "DEFAULT_DB", tmp_path / "scorecard.sqlite3")
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/ai-agent-scorecard")
        assert status == 200
        assert body["read_only"] is True
        assert body["execution_enabled"] is False
        assert body["pending_count"] == 0
        assert body["scorecard"]["reports"] == []
        assert body["minimum_samples"] == 100
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_scorecard_endpoint_validates_filters(monkeypatch, tmp_path):
    monkeypatch.setattr(prediction_journal, "DEFAULT_DB", tmp_path / "scorecard.sqlite3")
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert _request(server, "/api/ai-agent-scorecard?minimum_samples=1")[0] == 400
        assert _request(server, "/api/ai-agent-scorecard?horizon_bars=0")[0] == 400
        status, body = _request(server, "/api/ai-agent-scorecard?minimum_samples=20&horizon_bars=4&symbol=BTCUSDT&timeframe=15m")
        assert status == 200
        assert body["filters"] == {"symbol": "BTCUSDT", "timeframe": "15m", "horizon_bars": 4}
        assert body["minimum_samples"] == 20
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
