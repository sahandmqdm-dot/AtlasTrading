from datetime import UTC, datetime, timedelta

from atlas.research.paper_mark_collector import collect_paper_mark_snapshots


class Provider:
    def __init__(self, name, response=None, error=None):
        self.name = name
        self.response = response
        self.error = error
        self.calls = []

    def fetch_mark_price(self, symbol):
        self.calls.append(symbol)
        if self.error:
            raise self.error
        return self.response(symbol) if callable(self.response) else self.response


def quote(symbol, source, now, price=100):
    return {
        "symbol": symbol,
        "mark_price": price,
        "last_price": price + 1,
        "timestamp": now.isoformat(),
        "source": source,
    }


def test_mark_collector_uses_primary_and_returns_only_mark_price():
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    primary = Provider("bitget", lambda s: quote(s, "bitget", now, 101))
    backup = Provider("okx", lambda s: quote(s, "okx", now, 102))
    result = collect_paper_mark_snapshots(["BTCUSDT"], [primary, backup], now=now)
    assert result["status"] == "AVAILABLE"
    assert result["marks"]["BTCUSDT"]["price"] == 101
    assert result["marks"]["BTCUSDT"]["mark_kind"] == "exchange_mark_price"
    assert primary.calls == ["BTCUSDT"] and not backup.calls
    assert result["execution_enabled"] is False


def test_mark_collector_fails_over_on_provider_error():
    now = datetime.now(UTC)
    primary = Provider("bitget", error=TimeoutError("timeout"))
    backup = Provider("okx", lambda s: quote(s, "okx", now, 99))
    result = collect_paper_mark_snapshots(["ETHUSDT"], [primary, backup], now=now)
    assert result["status"] == "AVAILABLE"
    assert result["marks"]["ETHUSDT"]["source"] == "okx"


def test_mark_collector_rejects_stale_and_wrong_symbol():
    now = datetime.now(UTC)
    stale = Provider("bitget", lambda s: quote(s, "bitget", now - timedelta(minutes=2)))
    wrong = Provider("okx", lambda s: quote("XRPUSDT", "okx", now))
    result = collect_paper_mark_snapshots(["BTCUSDT"], [stale, wrong], now=now)
    assert result["status"] == "UNAVAILABLE"
    assert not result["marks"]


def test_mark_collector_accepts_okx_swap_symbol_alias():
    now = datetime.now(UTC)
    provider = Provider("okx", lambda s: quote("BTC-USDT-SWAP", "okx", now))
    result = collect_paper_mark_snapshots(["BTCUSDT"], [provider], now=now)
    assert result["status"] == "AVAILABLE"


def test_mark_collector_partial_and_duplicate_symbols():
    now = datetime.now(UTC)
    provider = Provider("bitget", lambda s: quote(s, "bitget", now) if s == "BTCUSDT" else None)
    result = collect_paper_mark_snapshots(["BTCUSDT", "BTCUSDT", "ETHUSDT"], [provider], now=now)
    assert result["requested_symbols"] == 2
    assert result["status"] == "PARTIAL"
    assert set(result["marks"]) == {"BTCUSDT"}


def test_mark_collector_validates_limits_and_clock():
    provider = Provider("bitget", {})
    for kwargs in ({"max_age_seconds": 0}, {"max_workers": 0}, {"now": datetime.now()}):
        try:
            collect_paper_mark_snapshots(["BTCUSDT"], [provider], **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid collector configuration accepted")
