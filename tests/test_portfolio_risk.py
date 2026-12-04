import pytest

from atlas.trading.portfolio_risk import PaperExposure, assess_paper_portfolio


def test_portfolio_risk_uses_fixed_quote_exposure_and_correlations():
    positions = [PaperExposure("BTC", "LONG", 100), PaperExposure("ETH", "LONG", 100)]
    returns = {"BTC": [1, 2, 3, 4], "ETH": [2, 4, 6, 8]}
    report = assess_paper_portfolio(positions, returns)
    assert report.allowed is False
    assert report.gross_notional == 200
    assert report.net_directional_notional == 200
    assert report.weighted_correlation_risk == pytest.approx(1.0)
    assert any("correlation" in reason for reason in report.reasons)


def test_portfolio_risk_accepts_diversified_opposing_paper_positions():
    positions = [PaperExposure("BTC", "LONG", 100), PaperExposure("ETH", "SHORT", 100)]
    returns = {"BTC": [1, 2, 3, 4], "ETH": [-1, 1, -1, 1]}
    report = assess_paper_portfolio(positions, returns, max_weighted_correlation=0.85)
    assert report.allowed
    assert report.net_directional_notional == 0


def test_portfolio_risk_fails_closed_when_pair_correlation_missing():
    positions = [PaperExposure("BTC", "LONG", 100), PaperExposure("ETH", "SHORT", 100)]
    report = assess_paper_portfolio(positions, {})
    assert not report.allowed
    assert "correlation evidence incomplete" in report.reasons[0]


def test_portfolio_risk_rejects_invalid_and_duplicate_positions():
    with pytest.raises(ValueError):
        assess_paper_portfolio([PaperExposure("BTC", "LONG", float("nan"))], {})
    with pytest.raises(ValueError):
        assess_paper_portfolio(
            [PaperExposure("BTC", "LONG", 100), PaperExposure("btc", "SHORT", 50)],
            {},
        )


def test_positive_return_correlation_is_not_concentration_for_opposing_positions():
    positions = [PaperExposure("BTC", "LONG", 100), PaperExposure("ETH", "SHORT", 100)]
    returns = {"btc": [1, 2, 3, 4], "eth": [2, 4, 6, 8]}
    report = assess_paper_portfolio(positions, returns)
    assert report.allowed
    assert report.max_pairwise_abs_correlation == pytest.approx(1.0)
    assert report.weighted_correlation_risk == pytest.approx(0.0)


def test_partial_pair_correlation_coverage_fails_closed():
    positions = [
        PaperExposure("BTC", "LONG", 100),
        PaperExposure("ETH", "LONG", 100),
        PaperExposure("SOL", "SHORT", 100),
    ]
    returns = {"BTC": [1, 2, 3], "ETH": [2, 4, 6]}
    report = assess_paper_portfolio(positions, returns)
    assert not report.allowed
    assert any("incomplete" in reason for reason in report.reasons)


def test_non_numeric_returns_are_treated_as_missing_evidence():
    positions = [PaperExposure("BTC", "LONG", 100), PaperExposure("ETH", "LONG", 100)]
    report = assess_paper_portfolio(positions, {"BTC": [1, 2, 3], "ETH": [1, "bad", 3]})
    assert not report.allowed
    assert report.weighted_correlation_risk is None


def test_portfolio_risk_validates_limit_types_and_return_keys():
    positions = [PaperExposure("BTC", "LONG", 100)]
    with pytest.raises(ValueError, match="positive integer"):
        assess_paper_portfolio(positions, {}, max_positions=1.5)
    with pytest.raises(ValueError, match="numeric"):
        assess_paper_portfolio(positions, {}, max_gross_notional="not-a-number")
    with pytest.raises(ValueError, match="collide"):
        assess_paper_portfolio(
            positions,
            {"btc": [1, 2, 3], " BTC ": [2, 3, 4]},
        )


def test_portfolio_risk_handles_string_return_series_as_missing_evidence():
    positions = [PaperExposure("BTC", "LONG", 100), PaperExposure("ETH", "LONG", 100)]
    report = assess_paper_portfolio(positions, {"BTC": "1234", "ETH": [1, 2, 3, 4]})
    assert not report.allowed
    assert report.weighted_correlation_risk is None


def test_empty_portfolio_is_allowed_without_fabricated_correlation_data():
    report = assess_paper_portfolio([], {})
    assert report.allowed
    assert report.position_count == 0
    assert report.gross_notional == 0
    assert report.net_directional_notional == 0
    assert report.weighted_correlation_risk == 0


def test_portfolio_risk_rejects_string_notional_and_boolean_limits():
    with pytest.raises(ValueError, match="notional"):
        assess_paper_portfolio([PaperExposure("BTC", "LONG", "100")], {})
    with pytest.raises(ValueError, match="numeric"):
        assess_paper_portfolio([], {}, max_gross_notional=True)


def test_portfolio_risk_handles_non_sequence_return_data_as_missing():
    positions = [PaperExposure("BTC", "LONG", 100), PaperExposure("ETH", "LONG", 100)]
    report = assess_paper_portfolio(positions, {"BTC": None, "ETH": [1, 2, 3]})
    assert not report.allowed
    assert report.weighted_correlation_risk is None


def test_portfolio_risk_reports_long_short_gross_and_concentration():
    positions = [
        PaperExposure("BTC", "LONG", 150),
        PaperExposure("ETH", "SHORT", 50),
    ]
    report = assess_paper_portfolio(positions, {"BTC": [1, 2, 3, 4], "ETH": [-1, 1, -1, 1]})
    assert report.long_notional == 150
    assert report.short_notional == 50
    assert report.largest_position_symbol == "BTC"
    assert report.largest_position_share == pytest.approx(0.75)
    assert report.risk_level == "WARNING"


def test_portfolio_risk_marks_high_gross_near_limit_as_warning():
    positions = [PaperExposure("BTC", "LONG", 400)]
    report = assess_paper_portfolio(positions, {}, max_gross_notional=500, max_directional_notional=500)
    assert report.allowed
    assert report.risk_level == "WARNING"
