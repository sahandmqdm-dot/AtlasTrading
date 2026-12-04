import pytest

from atlas.market_data.iran_fx import aggregate_quotes, _positive, IranFXError


def quote(provider, rate, ts=None):
    return {"provider": provider, "rate_toman": rate, "timestamp": ts, "basis": "test"}


def test_median_consensus_resists_outlier():
    result = aggregate_quotes([quote("a", 300000), quote("b", 299800), quote("c", 300100)], received_at=100)
    assert result["rate_toman"] == 300000
    assert result["source_count"] == 3
    assert result["status"] == "multi_source"


def test_two_sources_degraded_and_single_source_warns():
    two = aggregate_quotes([quote("a", 300000), quote("b", 299000)], received_at=100)
    one = aggregate_quotes([quote("a", 300000)], received_at=100)
    assert two["status"] == "two_sources"
    assert one["status"] == "single_source"


def test_stale_timestamp_is_rejected():
    result = aggregate_quotes([quote("a", 300000, 1)], received_at=100, stale_after_seconds=30)
    assert result["status"] == "unavailable"
    assert result["rate_toman"] is None


@pytest.mark.parametrize("value", [0, -5, "NaN", "Infinity", None])
def test_quote_validation(value):
    with pytest.raises(IranFXError):
        _positive(value)


def test_invalid_provider_quotes_are_excluded():
    result = aggregate_quotes([quote("valid", 300000), quote("bad", "NaN")], received_at=100)
    assert result["rate_toman"] == 300000
    assert result["source_count"] == 1
    assert result["status"] == "single_source"


def test_fetch_uses_multi_source_and_persists_last_good(monkeypatch, tmp_path):
    import atlas.market_data.iran_fx as fx

    monkeypatch.setattr(fx, "_CACHE_FILE", tmp_path / "fx-cache.json")
    monkeypatch.setattr(fx, "_LAST_GOOD", None)
    monkeypatch.setattr(fx, "PROVIDERS", (
        lambda: quote("source1", 300000),
        lambda: quote("source2", 299900),
        lambda: quote("source3", 300100),
    ))
    result = fx.fetch_iran_fx()
    assert result["source_count"] == 3
    assert result["status"] == "multi_source"
    assert (tmp_path / "fx-cache.json").exists()


def test_fetch_falls_back_to_last_good_when_all_sources_fail(monkeypatch, tmp_path):
    import atlas.market_data.iran_fx as fx

    monkeypatch.setattr(fx, "_CACHE_FILE", tmp_path / "fx-cache.json")
    monkeypatch.setattr(fx, "_LAST_GOOD", None)
    previous = aggregate_quotes([quote("a", 300000), quote("b", 299900)], received_at=100)
    fx._save_last_good(previous)
    monkeypatch.setattr(fx, "PROVIDERS", (lambda: (_ for _ in ()).throw(RuntimeError("offline")),))
    result = fx.fetch_iran_fx()
    assert result["status"] == "stale"
    assert result["stale"] is True
    assert result["fallback"] is True
    assert result["rate_toman"] == 299950


def test_robust_consensus_rejects_single_distant_provider_outlier():
    result = aggregate_quotes([
        quote("nobitex", 299950),
        quote("wallex", 299464),
        quote("bitpin", 299951),
        quote("ramzinex", 297307),
    ], received_at=100)
    assert result["rate_toman"] == 299950
    assert result["source_count"] == 3
    assert result["raw_source_count"] == 4
    assert [item["provider"] for item in result["outliers"]] == ["ramzinex"]
    assert result["errors"]["ramzinex"] == "quote rejected as robust median outlier"
