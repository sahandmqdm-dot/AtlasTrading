"""Focused tests for the standard-library Android dashboard backend."""
import pytest

from mobile_server import analyze_candles, classify_exchange_freshness, compare_exchange_prices, compute_oi_delta, resolve_bind_host
from core import exchange


@pytest.fixture(autouse=True)
def _clear_explicit_bind_override(monkeypatch):
    """Keep bind-discovery tests independent from the device's private .env override."""
    monkeypatch.delenv("ATLAS_BIND_HOST", raising=False)


def candles(values):
    return [
        {"open": value - 0.5, "high": value + 1, "low": value - 1,
         "close": value, "volume": 10}
        for value in values
    ]


def test_analyzer_returns_finite_metrics_for_valid_series():
    rows = candles([100 + i * 0.2 for i in range(80)])
    result = analyze_candles(rows)
    assert 0 <= result["rsi14"] <= 100
    assert result["ema20"] > result["ema50"]
    assert result["atr14_pct"] > 0
    assert result["bias"] == "Bullish"


def test_analyzer_rejects_insufficient_history():
    try:
        analyze_candles(candles([100 + i for i in range(20)]))
    except ValueError as exc:
        assert "55 candles" in str(exc)
    else:
        raise AssertionError("insufficient history must be rejected")


def test_analyzer_handles_flat_market_without_division_error():
    result = analyze_candles(candles([100] * 80))
    assert result["rsi14"] == 50
    assert result["atr14_pct"] > 0
    assert result["bias"] == "Mixed"


def test_live_execution_remains_fail_closed():
    assert exchange.DRY_RUN is True
    assert exchange.LIVE_TRADING_ENABLED is False
    try:
        exchange.place_order("BTCUSDT", "buy", 1)
    except RuntimeError as exc:
        assert "disabled" in str(exc)
    else:
        raise AssertionError("live order must never be submitted")


def test_server_bind_host_uses_private_hotspot_only(monkeypatch):
    import subprocess

    class Result:
        stdout = "swlan0: flags=4163<UP,BROADCAST,RUNNING>\n        inet 10.253.181.193 netmask 255.255.255.0"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
    assert resolve_bind_host() == "10.253.181.193"



def test_server_bind_host_supports_android_wlan0_interface(monkeypatch):
    import subprocess

    class Result:
        returncode = 0
        stdout = "wlan0: flags=4163<UP,BROADCAST,RUNNING,MULTICAST>\n        inet 192.168.1.101 netmask 255.255.255.0"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
    assert resolve_bind_host() == "192.168.1.101"

def test_server_bind_host_fails_closed_without_hotspot(monkeypatch):
    import subprocess

    class Result:
        stdout = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
    assert resolve_bind_host() == "127.0.0.1"


def test_server_bind_host_rejects_non_private_address(monkeypatch):
    import subprocess

    class Result:
        stdout = "swlan0: flags=4163<UP,BROADCAST,RUNNING>\n        inet 8.8.8.8 netmask 255.255.255.0"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
    assert resolve_bind_host() == "127.0.0.1"


def test_analyzer_rejects_non_finite_ohlc():
    rows = candles([100 + i * 0.1 for i in range(80)])
    rows[10]["high"] = float("nan")
    try:
        analyze_candles(rows)
    except ValueError as exc:
        assert "finite and positive" in str(exc)
    else:
        raise AssertionError("non-finite OHLC must be rejected")


def test_analyzer_rejects_inconsistent_ohlc_range():
    rows = candles([100 + i * 0.1 for i in range(80)])
    rows[10]["high"] = rows[10]["close"] - 1
    try:
        analyze_candles(rows)
    except ValueError as exc:
        assert "Inconsistent OHLC" in str(exc)
    else:
        raise AssertionError("invalid candle range must be rejected")


def test_mobile_http_responses_include_security_headers():
    from http.client import HTTPConnection
    from threading import Thread
    from http.server import ThreadingHTTPServer
    import json
    from mobile_server import Handler, HOST

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        health = json.loads(response.read())
        assert response.status == 200, payload.get("error")
        expected_access = "not required; loopback-only binding"
        assert health["api_authentication"] == expected_access
        assert response.getheader("X-Content-Type-Options") == "nosniff"
        assert response.getheader("X-Frame-Options") == "DENY"
        assert response.getheader("Referrer-Policy") == "no-referrer"
        assert "frame-ancestors 'none'" in response.getheader("Content-Security-Policy")
        connection.close()

        for path in ("/", "/api/health"):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            connection.request("HEAD", path)
            response = connection.getresponse()
            assert response.status == 200, payload.get("error")
            assert response.read() == b""
            assert int(response.getheader("Content-Length")) > 0
            connection.close()

        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        connection.request("GET", "/")
        response = connection.getresponse()
        response.read()
        assert response.status == 200, payload.get("error")
        assert response.getheader("X-Frame-Options") == "DENY"
        assert response.getheader("Content-Security-Policy")
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_server_bind_host_uses_termux_wifi_connectioninfo(monkeypatch):
    import subprocess

    class Result:
        returncode = 0
        stdout = '{"ip":"192.168.43.182","ssid":"router-wifi"}'

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
    assert resolve_bind_host() == "192.168.43.182"


def test_server_bind_host_rejects_public_termux_wifi_address(monkeypatch):
    import subprocess

    class Result:
        returncode = 0
        stdout = '{"ip":"8.8.8.8"}'

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
    assert resolve_bind_host() == "127.0.0.1"


def test_server_bind_host_rejects_unspecified_wifi_address(monkeypatch):
    import subprocess

    class Result:
        returncode = 0
        stdout = '{"ip":"0.0.0.0"}'

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Result())
    assert resolve_bind_host() == "127.0.0.1"


def test_market_universe_scores_liquidity_value_and_risk_separately():
    from mobile_server import score_market_universe

    rows = score_market_universe([
        {"symbol": "BTCUSDT", "turnover_24h": 1_000_000_000,
         "change_24h_pct": 1.2, "funding_rate": 0.0001},
        {"symbol": "THINUSDT", "turnover_24h": 10_000,
         "change_24h_pct": 18.0, "funding_rate": 0.002},
    ])
    assert len(rows) == 2
    btc, thin = rows
    assert btc["value_score"] > thin["value_score"]
    assert thin["risk_score"] > btc["risk_score"]
    assert thin["risk_level"] in {"HIGH", "EXTREME"}
    assert "large_24h_move" in thin["risk_factors"]
    assert "elevated_funding" in thin["risk_factors"]


def test_market_universe_rejects_invalid_and_non_finite_rows():
    from mobile_server import score_market_universe

    rows = score_market_universe([
        {"symbol": "BAD/USDT", "turnover_24h": 100, "change_24h_pct": 1, "funding_rate": 0},
        {"symbol": "NANUSDT", "turnover_24h": float("nan"), "change_24h_pct": 1, "funding_rate": 0},
        {"symbol": "GOODUSDT", "turnover_24h": 1000, "change_24h_pct": 0, "funding_rate": 0, "last_price": 10},
        {"symbol": "ZEROPRICEUSDT", "turnover_24h": 1000, "change_24h_pct": 0, "funding_rate": 0, "last_price": 0},
        {"symbol": "INFINITEPRICEUSDT", "turnover_24h": 1000, "change_24h_pct": 0, "funding_rate": 0, "last_price": float("inf")},
        {"symbol": "NANPRICEUSDT", "turnover_24h": 1000, "change_24h_pct": 0, "funding_rate": 0, "last_price": float("nan")},
    ])
    assert [row["symbol"] for row in rows] == ["GOODUSDT"]
    assert 0 <= rows[0]["value_score"] <= 100
    assert 0 <= rows[0]["risk_score"] <= 100


def test_futures_symbol_universe_falls_back_to_bitget_without_spot_mixing(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    import mobile_server
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))

    class BlockedBybit:
        def _get_json(self, path, params):
            raise RuntimeError("HTTP 403")

    class Bitget:
        def __init__(self, timeout_seconds=8):
            pass

        def fetch_available_symbols(self):
            return ["BTCUSDT", "ETHUSDT"]

    monkeypatch.setattr(mobile_server, "bybit", lambda: BlockedBybit())
    monkeypatch.setitem(sys.modules, "atlas.market_data.bitget", SimpleNamespace(
        BitgetMarketDataProvider=Bitget
    ))
    symbols, provider = mobile_server.fetch_available_futures_symbols()
    assert symbols == ["BTCUSDT", "ETHUSDT"]
    assert provider == "Bitget crypto USDT Futures primary"



def test_dropdown_universe_uses_exchange_crypto_instrument_catalogue(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    import mobile_server
    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))

    class CryptoBitget:
        def __init__(self, timeout_seconds=5):
            pass

        def fetch_available_symbols(self):
            return ["BTCUSDT", "ETHUSDT"]

    monkeypatch.setitem(sys.modules, "atlas.market_data.bitget", SimpleNamespace(
        BitgetMarketDataProvider=CryptoBitget
    ))
    symbols, provider = mobile_server.fetch_available_futures_symbols()
    assert symbols == ["BTCUSDT", "ETHUSDT"]
    assert provider == "Bitget crypto USDT Futures primary"



def test_market_risk_score_includes_intraday_range_volatility():
    from mobile_server import score_market_universe

    rows = score_market_universe([
        {"symbol": "CALMUSDT", "turnover_24h": 1000000,
         "change_24h_pct": 0.5, "funding_rate": 0.0001, "range_24h_pct": 2},
        {"symbol": "WIDEUSDT", "turnover_24h": 1000000,
         "change_24h_pct": 0.5, "funding_rate": 0.0001, "range_24h_pct": 30},
    ])
    calm, wide = rows
    assert wide["risk_score"] > calm["risk_score"]
    assert "wide_24h_range" in wide["risk_factors"]
    assert wide["value_score"] < calm["value_score"]


def test_http_writer_suppresses_expected_client_disconnects():
    from mobile_server import Handler

    class BrokenStream:
        def __init__(self, error):
            self.error = error

        def write(self, body):
            raise self.error

    class FakeHandler:
        def __init__(self, error):
            self.wfile = BrokenStream(error)

        def send_response(self, code):
            pass

        def send_header(self, name, value):
            pass

        def send_security_headers(self):
            pass

        def end_headers(self):
            pass

    for error in (BrokenPipeError(), ConnectionResetError(), ConnectionAbortedError()):
        assert Handler.write_response(
            FakeHandler(error), 200, "application/json", b"{}"
        ) is False



def test_crypto_ticker_filter_excludes_any_symbol_outside_verified_catalogue():
    from mobile_server import filter_crypto_ticker_rows

    rows = [
        {"symbol": "BTCUSDT", "lastPrice": "90000"},
        {"symbol": "NVDAUSDT", "lastPrice": "120"},
        {"symbol": "XAUUSDT", "lastPrice": "4000"},
        {"symbol": "ETHUSDT", "lastPrice": "3000"},
    ]
    filtered = filter_crypto_ticker_rows(rows, ["BTCUSDT", "ETHUSDT"])
    assert [row["symbol"] for row in filtered] == ["BTCUSDT", "ETHUSDT"]


def test_exchange_freshness_classifies_fresh_timestamp():
    assert classify_exchange_freshness(950_000, now_ms=1_000_000)["status"] == "fresh"


def test_exchange_freshness_classifies_stale_timestamp():
    result = classify_exchange_freshness(850_000, now_ms=1_000_000)
    assert result["status"] == "stale"
    assert result["age_seconds"] == 150.0


def test_exchange_freshness_detects_future_clock_skew():
    assert classify_exchange_freshness(1_040_000, now_ms=1_000_000)["status"] == "clock_skew"


def test_exchange_freshness_handles_missing_and_invalid_values():
    for value in (None, "", "n/a", float("nan"), float("inf"), -1):
        assert classify_exchange_freshness(value, now_ms=1_000_000)["status"] == "unknown"


def test_cross_exchange_price_comparison_detects_dispersion_and_outlier():
    result = compare_exchange_prices([
        {"source":"A","mark_price":100},
        {"source":"B","mark_price":100.1},
        {"source":"C","mark_price":102},
    ], threshold_pct=0.5)
    assert result["status"] == "divergent"
    assert result["outliers"] == ["C"]


def test_cross_exchange_comparison_rejects_invalid_prices():
    result = compare_exchange_prices([
        {"source":"bad","mark_price":float("nan")},
        {"source":"A","mark_price":100},
    ])
    assert result["status"] == "insufficient_sources"
    assert result["rejected_sources"] == ["bad"]


def test_cross_exchange_comparison_consistent_with_small_basis():
    result = compare_exchange_prices([
        {"source":"A","mark_price":100},
        {"source":"B","mark_price":100.2},
    ], threshold_pct=0.5)
    assert result["status"] == "consistent"
    assert result["outliers"] == []


def test_oi_delta_helper_returns_observed_percentage_change():
    result = compute_oi_delta(100, 125, interval="1h", provider="Mock")
    assert result["delta"] == 25
    assert result["delta_pct"] == 25
    assert result["source_status"] == "observed"


def test_oi_delta_helper_rejects_invalid_values():
    for prev, latest in ((0, 1), (1, 0), (float("nan"), 2), (2, float("inf"))):
        try:
            compute_oi_delta(prev, latest, interval="1h", provider="Mock")
        except ValueError:
            pass
        else:
            raise AssertionError("invalid OI must be rejected")


def test_exchange_risk_tiers_endpoint_returns_bybit_tiers_read_only(monkeypatch):
    from http.client import HTTPConnection
    from threading import Thread
    from http.server import ThreadingHTTPServer
    import json
    import mobile_server

    class FakeProvider:
        def fetch_position_tiers(self, symbol):
            assert symbol == "TSTUSDT"
            return [{
                "tier": 1, "min_notional": 0.0, "max_notional": 100000.0,
                "maintenance_margin_rate": 0.005, "initial_margin_rate": 0.01,
                "max_leverage": 100.0, "maintenance_margin_deduction": 0.0,
                "symbol": symbol, "source": "bybit_public_risk_limit",
            }]

    monkeypatch.setattr(mobile_server, "bybit", lambda: FakeProvider())
    monkeypatch.setattr(mobile_server, "get_snapshot", lambda symbol: {
        "symbol": symbol, "provider": "Bybit Linear last-resort fallback",
        "price": {"source": "bybit", "mark_price": 100.0},
    })
    monkeypatch.setattr(mobile_server, "cached", lambda key, loader: (loader(), False))
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        connection.request("GET", "/api/risk-tiers?symbol=TSTUSDT")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200, payload.get("error")
        assert payload["status"] == "available"
        assert payload["provider"] == "Bybit Linear"
        assert payload["mark_price_provider"] == "Bybit Linear last-resort fallback"
        assert payload["tiers"][0]["maintenance_margin_rate"] == 0.005
        assert payload["read_only"] is True
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_exchange_risk_tiers_endpoint_rejects_non_usdt_symbol():
    from http.client import HTTPConnection
    from threading import Thread
    from http.server import ThreadingHTTPServer
    import json
    from mobile_server import Handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        connection.request("GET", "/api/risk-tiers?symbol=BTCUSD")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 400
        assert payload["status"] == "invalid"
        assert payload["read_only"] is True
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_agent_engine_endpoint_returns_auditable_fifteen_specialist_packet(monkeypatch, tmp_path):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    import json

    import mobile_server
    import atlas.analysis.engine as engine
    import atlas.ai.prediction_journal as prediction_journal_module
    from atlas.ai.prediction_journal import PredictionJournal
    from atlas.market_data.base import OHLCV, ProviderCapabilities

    journal_path = tmp_path / "agent-engine-predictions.db"
    monkeypatch.setattr(prediction_journal_module, "DEFAULT_DB", journal_path)

    class LinearProvider:
        market_type = "linear"

        def capabilities(self):
            return ProviderCapabilities(futures_ohlcv=True)

        def fetch_ohlcv(self, symbol, timeframe, limit):
            now = datetime.now(UTC)
            latest_open = now.replace(second=0, microsecond=0)
            minute = (latest_open.minute // 15) * 15
            latest_open = latest_open.replace(minute=minute) - timedelta(minutes=15)
            rows = []
            for index in range(80):
                close = Decimal("100") + Decimal(index) / Decimal("10")
                rows.append(OHLCV(
                    timestamp=latest_open - timedelta(minutes=15 * (79 - index)),
                    open=close - Decimal("0.05"),
                    high=close + Decimal("0.2"),
                    low=close - Decimal("0.2"),
                    close=close,
                    volume=Decimal("100") + Decimal(index),
                    symbol=symbol,
                    timeframe=timeframe,
                    source="bybit",
                ))
            return rows[-limit:]

    import atlas.market_data.bitget as bitget_module
    import atlas.market_data.okx as okx_module
    import atlas.market_data.bybit as bybit_module
    provider = LinearProvider()
    provider.name = "bitget"
    original_fetch = provider.fetch_ohlcv
    def bitget_candles(symbol, timeframe, limit):
        rows = original_fetch(symbol, timeframe, limit)
        return [OHLCV(c.timestamp, c.open, c.high, c.low, c.close, c.volume,
                      c.symbol, c.timeframe, "bitget") for c in rows]
    provider.fetch_ohlcv = bitget_candles
    monkeypatch.setattr(bitget_module, "BitgetMarketDataProvider", lambda **kwargs: provider)
    okx_provider = LinearProvider(); okx_provider.name = "okx"
    bybit_provider = LinearProvider(); bybit_provider.name = "bybit"
    monkeypatch.setattr(okx_module, "OKXMarketDataProvider", lambda **kwargs: okx_provider)
    monkeypatch.setattr(bybit_module, "BybitMarketDataProvider", lambda **kwargs: bybit_provider)
    monkeypatch.setattr(engine, "save_snapshot", lambda **kwargs: 123)

    class FakePaperLedger:
        def get_open_position(self, symbol):
            return None
        def open_positions(self):
            return []

    monkeypatch.setattr(mobile_server, "get_paper_engine", lambda: (object(), FakePaperLedger()))
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        connection.request("GET", "/api/agent-engine?symbol=BTCUSDT&timeframe=15m")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200, json.dumps(payload, indent=2)
        assert payload["status"] == "computed"
        assert payload["analysis_state"] in {"ANALYSIS_COMPLETE", "ANALYSIS_PARTIAL"}
        assert payload["source_diversity"] == "SINGLE_PROVIDER"
        assert payload["provider_count"] == 1
        assert payload["provider"] == "bybit"
        assert payload["provider_attempts"][-1] == "bybit: selected"
        assert payload["futures_risk_gate"]["status"] == "BLOCKED"
        assert payload["research_readiness"]["risk_status"] == "BLOCK"
        assert payload["paper_review_ready"] is False
        assert len(payload["market_snapshot_id"]) == 24
        assert payload["snapshot_provenance"]["provider"] == "bybit"
        assert payload["snapshot_provenance"]["status"] in {"VALID", "BLOCKED"}
        assert len(payload["specialists"]) == 15
        assert len({item["name"] for item in payload["specialists"]}) == 15
        assert payload["consensus"]["side"] in {"LONG", "SHORT", "HOLD"}
        assert payload["adjudicator"]["status"] in {"DECIDED", "INCONCLUSIVE", "VETO", "REJECTED"}
        assert payload["audit"]["specialist_count"] == 15
        assert payload["chief_intelligence"]["recommendation"] == "NO_TRADE"
        assert payload["chief_intelligence"]["status"] == "BLOCKED"
        assert payload["chief_intelligence"]["execution_authorization"] == "NONE"
        assert payload["chief_intelligence"]["mark_snapshot_verified"] is False
        assert len(payload["specialists"]) == 15
        assert all(item["evidence_family"] for item in payload["specialists"])
        assert all(item["chief_feedback"] != "ACCEPTED_BY_CHIEF" for item in payload["specialists"])
        assert sum(payload["chief_feedback_counts"].values()) == 15
        assert payload["agent_bridge"]["status"] == "CONNECTED"
        assert payload["agent_bridge"]["linked_reports"] == 15
        assert all(item["consensus_role"] != "NOT_LINKED" for item in payload["specialists"])
        assert all(item["adjudicator_reviewed"] for item in payload["specialists"])
        assert all(item["execution_authorization"] == "NONE" for item in payload["specialists"])
        assert payload["paper_review_ready"] is False
        if payload["analysis_state"] == "ANALYSIS_COMPLETE":
            assert payload["forecast_journal"]["status"] == "captured_or_already_captured"
            assert payload["forecast_journal"]["observation_count"] == 51
            journal = PredictionJournal(journal_path)
            assert len(journal.pending(limit=100)) == 51
        else:
            assert payload["forecast_journal"]["status"] == "skipped"
        assert payload["market_context"]["window_vwap_valid"] is True
        assert payload["market_context"]["window_vwap"] > 0
        assert payload["market_context"]["window_vwap_position"] in {"above", "below", "at"}
        assert payload["market_context"]["window_vwap_slope_direction"] in {"rising", "falling", "flat"}
        assert payload["market_context"]["window_vwap_cross"] in {"reclaim", "rejection", "none"}
        assert "window_vwap_volume_confirmed" in payload["market_context"]
        assert len(payload["audit"]["input_sha256"]) == 64
        assert len(payload["audit"]["output_sha256"]) == 64
        assert payload["execution"]["read_only"] is True
        assert payload["execution"]["live_trading_enabled"] is False
        assert payload["execution"]["order_execution"] is False
        assert payload["execution"]["paper_simulation"] is True
        assert payload["paper_execution"]["status"] == "NOT_READY"
        assert payload["paper_execution"]["action"] == "NO_ACTION"
        assert payload["paper_execution"]["open_position_count"] == 0
        assert payload["trade_candidate"] in {"LONG", "SHORT", "HOLD"}
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_agent_engine_endpoint_rejects_invalid_timeframe():
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    import json
    from mobile_server import Handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        connection.request("GET", "/api/agent-engine?symbol=BTCUSDT&timeframe=2m")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 400
        assert payload["status"] == "invalid"
        assert payload["read_only"] is True
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_market_universe_requires_turnover_open_interest_and_tight_spread_for_eligibility():
    from mobile_server import score_market_universe

    rows = score_market_universe([
        {"symbol": "READYUSDT", "turnover_24h": 50_000_000,
         "change_24h_pct": 1.0, "funding_rate": 0.0001,
         "open_interest_value_usd": 20_000_000, "spread_bps": 4.0,
         "range_24h_pct": 4.0, "last_price": 100},
        {"symbol": "LOWOIUSDT", "turnover_24h": 50_000_000,
         "change_24h_pct": 1.0, "funding_rate": 0.0001,
         "open_interest_value_usd": 1_000_000, "spread_bps": 4.0,
         "range_24h_pct": 4.0, "last_price": 100},
        {"symbol": "WIDESPREADUSDT", "turnover_24h": 50_000_000,
         "change_24h_pct": 1.0, "funding_rate": 0.0001,
         "open_interest_value_usd": 20_000_000, "spread_bps": 22.0,
         "range_24h_pct": 4.0, "last_price": 100},
        {"symbol": "NOOIMETRICUSDT", "turnover_24h": 50_000_000,
         "change_24h_pct": 1.0, "funding_rate": 0.0001,
         "spread_bps": 4.0, "range_24h_pct": 4.0, "last_price": 100},
    ])
    by_symbol = {row["symbol"]: row for row in rows}
    assert by_symbol["READYUSDT"]["scan_eligible"] is True
    assert by_symbol["LOWOIUSDT"]["scan_eligible"] is False
    assert "open_interest_below_5m_usd" in by_symbol["LOWOIUSDT"]["scan_blockers"]
    assert by_symbol["WIDESPREADUSDT"]["scan_eligible"] is False
    assert "spread_above_15_bps" in by_symbol["WIDESPREADUSDT"]["scan_blockers"]
    assert by_symbol["NOOIMETRICUSDT"]["scan_eligible"] is False
    assert "open_interest_value_missing" in by_symbol["NOOIMETRICUSDT"]["scan_blockers"]


def test_market_universe_rejects_non_finite_open_interest_and_spread():
    from mobile_server import score_market_universe

    rows = score_market_universe([
        {"symbol": "GOODUSDT", "turnover_24h": 50_000_000,
         "open_interest_value_usd": 10_000_000, "spread_bps": 3.0},
        {"symbol": "BAD_OIUSDT", "turnover_24h": 50_000_000,
         "open_interest_value_usd": float("nan"), "spread_bps": 3.0},
        {"symbol": "BAD_SPREADUSDT", "turnover_24h": 50_000_000,
         "open_interest_value_usd": 10_000_000, "spread_bps": float("inf")},
    ])
    assert [row["symbol"] for row in rows] == ["GOODUSDT"]


def test_persistent_symbol_cache_is_used_without_exchange_call(monkeypatch, tmp_path):
    import json
    import mobile_server

    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    cache = tmp_path / "runtime" / "state" / "futures_symbols.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({
        "symbols": ["BTCUSDT", "ETHUSDT", "INVALID"],
        "provider": "Bitget crypto USDT Futures primary",
        "fetched_at": __import__("time").time(),
    }), encoding="utf-8")
    symbols, provider = mobile_server.fetch_available_futures_symbols()
    assert symbols == ["BTCUSDT", "ETHUSDT"]
    assert provider.endswith("(persistent cache)")


def test_persistent_symbol_cache_stale_fallback_is_bounded(monkeypatch, tmp_path):
    import json
    import time
    import sys
    from types import SimpleNamespace
    import mobile_server

    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    cache = tmp_path / "runtime" / "state" / "futures_symbols.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({
        "symbols": ["BTCUSDT", "ETHUSDT"],
        "provider": "Bitget crypto USDT Futures primary",
        "fetched_at": time.time() - 12 * 3600,
    }), encoding="utf-8")

    class FailingProvider:
        def __init__(self, timeout_seconds=5):
            pass
        def fetch_available_symbols(self):
            raise RuntimeError("simulated network failure")

    monkeypatch.setitem(sys.modules, "atlas.market_data.bitget", SimpleNamespace(
        BitgetMarketDataProvider=FailingProvider
    ))
    monkeypatch.setitem(sys.modules, "atlas.market_data.okx", SimpleNamespace(
        OKXMarketDataProvider=FailingProvider
    ))
    class FailingBybit:
        def fetch_available_symbols(self):
            raise RuntimeError("simulated network failure")
    monkeypatch.setattr(mobile_server, "bybit", lambda: FailingBybit())

    symbols, provider = mobile_server.fetch_available_futures_symbols()
    assert symbols == ["BTCUSDT", "ETHUSDT"]
    assert "stale cache" in provider


def test_persistent_symbol_cache_rejects_cache_older_than_48_hours(monkeypatch, tmp_path):
    import json
    import time
    import sys
    from types import SimpleNamespace
    import mobile_server

    monkeypatch.setattr(mobile_server, "__file__", str(tmp_path / "mobile_server.py"))
    cache = tmp_path / "runtime" / "state" / "futures_symbols.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({
        "symbols": ["BTCUSDT"],
        "provider": "old",
        "fetched_at": time.time() - 49 * 3600,
    }), encoding="utf-8")

    class FailingProvider:
        def __init__(self, timeout_seconds=5):
            pass
        def fetch_available_symbols(self):
            raise RuntimeError("network down")
    monkeypatch.setitem(sys.modules, "atlas.market_data.bitget", SimpleNamespace(
        BitgetMarketDataProvider=FailingProvider
    ))
    monkeypatch.setitem(sys.modules, "atlas.market_data.okx", SimpleNamespace(
        OKXMarketDataProvider=FailingProvider
    ))
    class FailingBybit:
        def fetch_available_symbols(self):
            raise RuntimeError("network down")
    monkeypatch.setattr(mobile_server, "bybit", lambda: FailingBybit())
    try:
        mobile_server.fetch_available_futures_symbols()
    except RuntimeError as exc:
        assert "bitget" in str(exc) and "bybit" in str(exc)
    else:
        raise AssertionError("cache older than 48 hours must not be used")


def test_lan_dashboard_requires_basic_auth_but_keeps_minimal_health_public(monkeypatch):
    import base64
    import json
    import os
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    import pytest
    import mobile_server

    if mobile_server.HOST == "127.0.0.1":
        pytest.skip("No private Wi-Fi interface available")
    username, password = "atlas-test", "test-password-with-at-least-20-chars"
    monkeypatch.setenv("ATLAS_LAN_USERNAME", username)
    monkeypatch.setenv("ATLAS_LAN_PASSWORD", password)
    server = ThreadingHTTPServer((mobile_server.HOST, 0), mobile_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection(mobile_server.HOST, server.server_port, timeout=3)
        connection.request("GET", "/")
        response = connection.getresponse()
        response.read()
        assert response.status == 401
        assert response.getheader("WWW-Authenticate", "").startswith("Basic ")
        connection.close()

        connection = HTTPConnection(mobile_server.HOST, server.server_port, timeout=3)
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        health = json.loads(response.read())
        assert response.status == 200, payload.get("error")
        assert health["api_authentication"] == "basic authentication required for dashboard and data APIs"
        assert health["lan_auth_configured"] is True
        connection.close()

        authorization = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        connection = HTTPConnection(mobile_server.HOST, server.server_port, timeout=3)
        connection.request("GET", "/", headers={"Authorization": authorization})
        response = connection.getresponse()
        body = response.read()
        assert response.status == 200 and b"ATLAS TRADING AI" in body
        assert b"STORAGE" in body
        connection.close()

        connection = HTTPConnection(mobile_server.HOST, server.server_port, timeout=3)
        connection.request("GET", "/api/storage-health", headers={"Authorization": authorization})
        response = connection.getresponse()
        storage = json.loads(response.read())
        assert response.status == 200
        assert storage["status"] in {"HEALTHY", "WARNING", "CRITICAL"}
        assert storage["research_writes_allowed"] is (storage["status"] == "HEALTHY")
        assert storage["read_only"] is True
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_analysis_endpoint_returns_single_provider_coherent_mtf_snapshot(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    from types import SimpleNamespace
    import json
    import sys

    import mobile_server
    from atlas.market_data.base import OHLCV, ProviderCapabilities

    class FakeLinearProvider:
        def __init__(self, name):
            self.name = name

        def capabilities(self):
            return ProviderCapabilities(futures_ohlcv=True)

        def fetch_ohlcv(self, symbol, timeframe, limit=100):
            interval = {"15m": 900, "1h": 3600, "4h": 14400}[timeframe]
            now = datetime.now(UTC)
            latest_open = now.replace(microsecond=0) - timedelta(seconds=interval + 5)
            latest_open -= timedelta(seconds=int(latest_open.timestamp()) % interval)
            rows = []
            for index in range(100):
                close = Decimal("100") + Decimal(index) / Decimal("10")
                rows.append(OHLCV(
                    latest_open - timedelta(seconds=interval * (99-index)),
                    close - Decimal("0.05"), close + Decimal("0.2"),
                    close - Decimal("0.2"), close, Decimal("100"),
                    symbol, timeframe, self.name,
                ))
            return rows[-limit:]

    bitget = FakeLinearProvider("bitget")
    okx = FakeLinearProvider("okx")
    bybit = FakeLinearProvider("bybit")
    monkeypatch.setitem(sys.modules, "atlas.market_data.bitget", SimpleNamespace(
        BitgetMarketDataProvider=lambda **kwargs: bitget
    ))
    monkeypatch.setitem(sys.modules, "atlas.market_data.okx", SimpleNamespace(
        OKXMarketDataProvider=lambda **kwargs: okx
    ))
    monkeypatch.setitem(sys.modules, "atlas.market_data.bybit", SimpleNamespace(
        BybitMarketDataProvider=lambda **kwargs: bybit
    ))
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        connection.request("GET", "/api/analysis?symbol=TSTUSDT")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200, payload.get("error")
        assert payload["source_diversity"] == "SINGLE_PROVIDER"
        assert payload["provider_count"] == 1
        assert set(payload["provider_by_timeframe"].values()) == {"bitget"}
        assert payload["snapshot_provenance"]["coherent"] is True
        assert set(payload["snapshot_provenance"]["timeframes"]) == {"15m", "1h", "4h"}
        assert len(payload["market_snapshot_id"]) == 24
        assert bitget.name == payload["provider"]
        assert okx.name == "okx" and bybit.name == "bybit"
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_paper_kill_switch_http_trip_and_confirmed_reset(monkeypatch):
    import json
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import RLock, Thread
    import mobile_server

    class FakeState:
        def __init__(self):
            self.tripped = False
            self.reason = ""
            self.changed_at = None

    class FakeKillSwitch:
        def __init__(self):
            self.current = FakeState()

        def trip(self, reason):
            self.current.tripped = True
            self.current.reason = reason
            return self.current

        def reset(self, *, confirmed=False):
            assert confirmed is True
            self.current.tripped = False
            self.current.reason = "reset"
            return self.current

    class FakeEngine:
        def __init__(self):
            self.kill_switch = FakeKillSwitch()

    engine = FakeEngine()
    monkeypatch.setattr(mobile_server, "get_paper_engine", lambda: (engine, object()))
    monkeypatch.setattr(mobile_server, "_paper_engine_lock", RLock())
    monkeypatch.setattr(mobile_server.Handler, "_authorize_lan_request", lambda self: True)
    monkeypatch.setattr(mobile_server.Handler, "_is_local_device_request", lambda self: True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        origin = f"http://127.0.0.1:{server.server_port}"
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = json.dumps({"action": "trip", "reason": "test emergency"})
        connection.request("POST", "/api/paper/kill-switch", body=body,
                           headers={"Content-Type": "application/json", "Origin": origin})
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200
        assert payload["kill_switch"]["tripped"] is True
        assert payload["kill_switch"]["reason"] == "test emergency"
        assert payload["kill_switch"]["live_trading_enabled"] is False
        assert payload["kill_switch"]["order_execution"] is False
        connection.close()

        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = json.dumps({"action": "reset", "confirmation": "wrong phrase"})
        connection.request("POST", "/api/paper/kill-switch", body=body,
                           headers={"Content-Type": "application/json", "Origin": origin})
        response = connection.getresponse()
        assert response.status == 403
        response.read()
        assert engine.kill_switch.current.tripped is True
        connection.close()

        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = json.dumps({"action": "reset", "confirmation": "RESET EMERGENCY STOP"})
        connection.request("POST", "/api/paper/kill-switch", body=body,
                           headers={"Content-Type": "application/json", "Origin": origin})
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200
        assert payload["kill_switch"]["tripped"] is False
        assert payload["kill_switch"]["mode"] == "PAPER_ONLY"
        assert payload["kill_switch"]["order_execution"] is False
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_paper_kill_switch_rejects_cross_origin_request(monkeypatch):
    import json
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    import mobile_server

    class ForbiddenEngine:
        def __init__(self):
            self.called = False
            self.kill_switch = self
        def trip(self, reason):
            self.called = True
            raise AssertionError("cross-origin request must not reach kill switch")

    engine = ForbiddenEngine()
    monkeypatch.setattr(mobile_server, "get_paper_engine", lambda: (engine, object()))
    monkeypatch.setattr(mobile_server.Handler, "_authorize_lan_request", lambda self: True)
    monkeypatch.setattr(mobile_server.Handler, "_is_local_device_request", lambda self: True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = json.dumps({"action": "trip", "reason": "should not run"})
        connection.request("POST", "/api/paper/kill-switch", body=body,
                           headers={"Content-Type": "application/json", "Origin": "https://attacker.invalid"})
        response = connection.getresponse()
        assert response.status == 403
        response.read()
        assert engine.called is False
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_mobile_dashboard_renders_chief_and_per_agent_feedback_fields():
    from mobile_server import PAGE

    assert 'chief_intelligence' in PAGE
    assert 'CHIEF INTELLIGENCE:' in PAGE
    assert 'Evidence family' in PAGE
    assert 'Chief feedback' in PAGE
    assert 'ACCEPTED_BY_CHIEF' in PAGE
    assert 'ALIGNED_BUT_CHIEF_BLOCKED' in PAGE
    assert 'CONFLICTS_WITH_ADJUDICATOR' in PAGE


def test_exchange_risk_tiers_endpoint_uses_bitget_when_bitget_mark_is_selected(monkeypatch):
    from http.client import HTTPConnection
    from threading import Thread
    from http.server import ThreadingHTTPServer
    import json
    import mobile_server
    from atlas.market_data.bitget import BitgetMarketDataProvider

    class FakeProvider:
        def fetch_position_tiers(self, symbol):
            assert symbol == "ZECUSDT"
            return [{
                "tier": 1, "min_notional": 0.0, "max_notional": 20000.0,
                "maintenance_margin_rate": 0.01, "initial_margin_rate": None,
                "max_leverage": 75.0, "maintenance_margin_deduction": 0.0,
                "maintenance_margin_deduction_verified": False,
                "symbol": symbol, "source": "bitget_public_position_tier",
            }]

    monkeypatch.setattr(mobile_server, "get_snapshot", lambda symbol: {
        "symbol": symbol, "provider": "Bitget crypto USDT Futures",
        "price": {"source": "bitget", "mark_price": 900.0},
    })
    monkeypatch.setattr(mobile_server, "cached", lambda key, loader: (loader(), False))
    monkeypatch.setattr(BitgetMarketDataProvider, "fetch_position_tiers",
                        lambda self, symbol: FakeProvider().fetch_position_tiers(symbol))
    server = ThreadingHTTPServer(("127.0.0.1", 0), mobile_server.Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        connection.request("GET", "/api/risk-tiers?symbol=ZECUSDT")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200
        assert payload["provider"] == "Bitget USDT Futures"
        assert payload["mark_price_provider"] == "Bitget crypto USDT Futures"
        assert payload["tiers"][0]["source"] == "bitget_public_position_tier"
        assert payload["tiers"][0]["maintenance_margin_deduction_verified"] is False
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_market_context_api_exposes_provider_specific_spot_routes():
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    import json
    from mobile_server import Handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        connection.request("GET", "/api/market-context?mode=SPOT_IRT&symbol=BTCIRT")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200
        assert payload["status"] == "validated"
        assert payload["read_only"] is True
        assert payload["trading_enabled"] is False
        assert payload["data_route_status"] == "spot_route_not_integrated"
        assert payload["provider_routes"]["spot_ohlcv"] == ["nobitex"]
        assert payload["provider_routes"]["spot_ticker"] == ["nobitex", "ramzinex"]
        assert payload["capabilities"]["derivatives_risk"] is False
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_market_context_api_rejects_mismatched_market_symbol():
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    import json
    from mobile_server import Handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        connection.request("GET", "/api/market-context?mode=FUTURES_USDT&symbol=BTCIRT")
        response = connection.getresponse()
        payload = json.loads(response.read())
        assert response.status == 400
        assert payload["status"] == "invalid"
        assert payload["read_only"] is True
        assert payload["trading_enabled"] is False
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
