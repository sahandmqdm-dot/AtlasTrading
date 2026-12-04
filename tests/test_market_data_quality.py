from datetime import UTC, datetime, timedelta

from atlas.market_data.quality import evaluate_futures_data_quality


NOW = datetime(2026, 12, 2, 20, 0, tzinfo=UTC)


def evidence(**overrides):
    data = {
        "provider": "bybit", "symbol": "BTCUSDT", "contract_id": "BTCUSDT",
        "market_type": "linear_perpetual", "quote": "USDT",
        "observed_at": (NOW - timedelta(seconds=1)).isoformat(),
        "metrics_observed_at": (NOW - timedelta(seconds=2)).isoformat(),
        "candles": [{
            "timestamp": (NOW - timedelta(minutes=5)).isoformat(),
            "open": 100, "high": 102, "low": 99, "close": 101, "volume": 10,
        }],
        "expected_candle_count": 1,
        "cross_venue": {"status": "COMPARABLE_DIAGNOSTIC_ONLY", "divergence_bps": 1.0},
        "orderbook": {"best_bid": 100, "best_ask": 100.01, "age_seconds": 1},
    }
    data.update(overrides)
    return data


def test_complete_high_quality_evidence_passes_research_gate():
    report = evaluate_futures_data_quality(evidence(), now=NOW)
    assert report.status == "PASS"
    assert report.gate == "ALLOW_RESEARCH"
    assert report.score >= 80


def test_missing_dimensions_are_unknown_and_hold_not_optimistically_scored():
    data = evidence()
    data.pop("orderbook")
    report = evaluate_futures_data_quality(data, now=NOW)
    assert report.gate == "HOLD"
    assert report.status == "INCOMPLETE_EVIDENCE"
    assert "orderbook" in report.missing_evidence
    assert next(d for d in report.dimensions if d.name == "microstructure").score is None


def test_stale_mark_is_hard_block_even_if_other_dimensions_score_high():
    report = evaluate_futures_data_quality(
        evidence(observed_at=(NOW - timedelta(seconds=60)).isoformat()), now=NOW
    )
    assert report.gate == "BLOCK"
    assert "stale_feed:observed_at" in report.hard_failures


def test_future_timestamp_is_hard_block():
    report = evaluate_futures_data_quality(
        evidence(observed_at=(NOW + timedelta(minutes=1)).isoformat()), now=NOW
    )
    assert "future_timestamp:observed_at" in report.hard_failures


def test_incomplete_candles_are_hard_block():
    report = evaluate_futures_data_quality(
        evidence(expected_candle_count=2), now=NOW
    )
    assert "incomplete_candle_window" in report.hard_failures


def test_contract_mismatch_is_hard_block():
    report = evaluate_futures_data_quality(
        evidence(market_type="spot"), now=NOW
    )
    assert "unsupported_market_type" in report.hard_failures


def test_cross_venue_divergence_above_limit_blocks():
    report = evaluate_futures_data_quality(
        evidence(cross_venue={"status": "COMPARABLE_DIAGNOSTIC_ONLY", "divergence_bps": 15}),
        now=NOW,
    )
    assert "cross_venue_divergence_exceeded" in report.hard_failures


def test_crossed_orderbook_blocks():
    report = evaluate_futures_data_quality(
        evidence(orderbook={"best_bid": 101, "best_ask": 100, "age_seconds": 1}),
        now=NOW,
    )
    assert "crossed_or_locked_orderbook" in report.hard_failures


def test_binance_provider_is_rejected_by_policy():
    report = evaluate_futures_data_quality(evidence(provider="binance"), now=NOW)
    assert "excluded_provider" in report.hard_failures


def test_naive_clock_is_rejected():
    import pytest
    with pytest.raises(ValueError):
        evaluate_futures_data_quality(evidence(), now=datetime(2026, 12, 2, 20, 0))


def test_ohlcv_consumer_profile_does_not_fake_missing_book_or_cross_venue():
    data = evidence()
    data.pop("cross_venue")
    data.pop("orderbook")
    report = evaluate_futures_data_quality(
        data, now=NOW,
        required_dimensions=("freshness", "completeness", "contract_integrity"),
    )
    assert report.gate == "ALLOW_RESEARCH"
    assert report.missing_evidence == ()
    assert next(d for d in report.dimensions if d.name == "microstructure").status == "NOT_REQUIRED"


def test_full_profile_still_holds_when_cross_venue_and_book_are_missing():
    data = evidence()
    data.pop("cross_venue")
    data.pop("orderbook")
    report = evaluate_futures_data_quality(data, now=NOW)
    assert report.gate == "HOLD"
    assert {"cross_venue", "orderbook"} <= set(report.missing_evidence)


def test_unknown_required_dimension_rejected():
    import pytest
    with pytest.raises(ValueError):
        evaluate_futures_data_quality(evidence(), now=NOW, required_dimensions=("freshness", "magic"))


def test_15m_completed_candle_can_pass_research_profile_with_explicit_window():
    data = evidence(observed_at=(NOW - timedelta(minutes=13)).isoformat())
    data.pop("metrics_observed_at")
    report = evaluate_futures_data_quality(
        data,
        now=NOW,
        max_mark_age_seconds=22.5 * 60,
        min_score=75.0,
        required_dimensions=("freshness", "completeness", "contract_integrity"),
    )
    assert report.gate == "ALLOW_RESEARCH"
    assert report.score >= 75.0
    assert report.score < 80.0
