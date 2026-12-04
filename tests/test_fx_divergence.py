import pytest
from atlas.market_data.fx_divergence import FXDivergenceAnalyzer


def test_exchange_premium_and_direction():
    a = FXDivergenceAnalyzer(stale_seconds=100)
    a.add("Alanchand", "USDT", 300000, 1000)
    a.add("Nobitex", "USDT", 302300, 1000)
    d = a.compare("Alanchand", "USDT", "Nobitex", "USDT", now=1010)
    assert d["status"] == "ok"
    assert d["direction"] == "exchange_above"
    assert d["premium_pct"] == pytest.approx(0.7666667)
    assert d["delta_toman"] == pytest.approx(2300)


def test_stale_quotes_block_comparison():
    a = FXDivergenceAnalyzer(stale_seconds=20)
    a.add("ref", "USDT", 300000, 100)
    a.add("exchange", "USDT", 300500, 100)
    d = a.compare("ref", "USDT", "exchange", "USDT", now=130)
    assert d["status"] == "stale"
    assert d["premium_pct"] is None


def test_trend_uses_timestamped_window():
    a = FXDivergenceAnalyzer()
    a.add("ref", "USDT", 300000, 1000)
    a.add("ref", "USDT", 301000, 1300)
    a.add("ref", "USDT", 302000, 1600)
    t = a.trend("ref", "USDT", 1000, now=1600)
    assert t["status"] == "ok"
    assert t["change_toman"] == 2000
    assert t["change_pct"] == pytest.approx(0.6666667)


def test_rejects_bad_prices_and_backwards_timestamps():
    a = FXDivergenceAnalyzer()
    with pytest.raises(ValueError):
        a.add("x", "USDT", float("nan"), 100)
    a.add("x", "USDT", 300000, 200)
    with pytest.raises(ValueError):
        a.add("x", "USDT", 300100, 199)


def test_history_is_bounded():
    a = FXDivergenceAnalyzer(max_points=3)
    for i in range(1, 6):
        a.add("x", "USDT", 300000+i, i)
    assert len(a.series("x", "USDT")) == 3
    assert a.series("x", "USDT")[0].timestamp == 3
