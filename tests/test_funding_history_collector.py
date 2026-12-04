from datetime import UTC, datetime

from scripts.android import collect_funding_history as collector


def test_collect_once_keeps_venues_separate_and_isolates_provider_failures(tmp_path, monkeypatch):
    class FakeBitget:
        def __init__(self, **kwargs):
            pass
        def fetch_funding_rate_history(self, symbol, *, page_size, page_no):
            return [{
                "symbol": symbol, "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
                "funding_rate": 0.0001, "source": "bitget",
            }]

    class FakeBybit:
        def __init__(self, **kwargs):
            pass
        def fetch_funding_rate_history(self, symbol, *, limit):
            if symbol == "ETHUSDT":
                raise RuntimeError("simulated provider outage")
            return {"2026-01-01T00:00:00+00:00": -0.0002}

    monkeypatch.setattr(collector, "BitgetMarketDataProvider", FakeBitget)
    monkeypatch.setattr(collector, "BybitMarketDataProvider", FakeBybit)
    store = collector.OHLCVDatasetStore(tmp_path / "funding.sqlite")

    reports = collector.collect_once(store, ("BTCUSDT", "ETHUSDT"))
    assert [r["status"] for r in reports] == ["ok", "ok", "ok", "error"]
    assert store.get_funding_rates("BTCUSDT", source="bitget")[
        "2026-01-01T00:00:00+00:00"
    ] == 0.0001
    assert store.get_funding_rates("BTCUSDT", source="bybit")[
        "2026-01-01T00:00:00+00:00"
    ] == -0.0002
    assert len(store.funding_manifest("BTCUSDT")["sources"]) == 2
