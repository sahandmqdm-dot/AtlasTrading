from pathlib import Path

from atlas_edge.adapters.global_perp import MexcPublicAdapter
from atlas_edge.candle_collector import CandleCollector


def test_mexc_futures_rest_uses_current_official_api_domain():
    assert MexcPublicAdapter.BASE_URL == "https://contract.mexc.com"


def test_mexc_candle_rest_uses_current_official_api_domain(tmp_path):
    collector = CandleCollector(
        catalog=tmp_path / "catalog.sqlite3",
        database=tmp_path / "events.sqlite3",
        limit_per_venue=1,
    )
    url = collector.build_url("mexc", "BTC_USDT", 1797867000)
    assert url.startswith("https://contract.mexc.com/api/v1/contract/kline/")