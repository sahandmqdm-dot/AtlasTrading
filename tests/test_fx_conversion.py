from decimal import Decimal
import pytest

from atlas.market_data.fx_conversion import (
    convert_rial_to_usd_equivalent,
    extract_usdt_irr_rate,
)


def test_rial_usd_equivalent_uses_usdt_rial_proxy_and_keeps_toman():
    result = convert_rial_to_usd_equivalent("2980000", "2980000")
    assert result.usd_equivalent == Decimal("1")
    assert result.toman_amount == Decimal("298000")
    assert result.rial_amount == Decimal("2980000")
    assert "USDT proxy" in result.basis


def test_fx_rate_extraction_requires_single_usdt_irr_pair():
    rows = [{"base": "USDT", "quote": "IRR", "last": "3000000"}]
    assert extract_usdt_irr_rate(rows) == Decimal("3000000")
    with pytest.raises(ValueError):
        extract_usdt_irr_rate([])
    with pytest.raises(ValueError):
        extract_usdt_irr_rate(rows + rows)


@pytest.mark.parametrize("amount,rate", [(-1, 1), (1, 0), (1, "NaN"), ("Infinity", 1)])
def test_fx_conversion_rejects_invalid_amount_or_rate(amount, rate):
    with pytest.raises(ValueError):
        convert_rial_to_usd_equivalent(amount, rate)


def test_fx_rate_extraction_rejects_non_finite_or_non_positive_rates():
    for rate in (0, -1, "NaN", "Infinity", None):
        with pytest.raises(ValueError):
            extract_usdt_irr_rate([{"base": "USDT", "quote": "IRR", "last": rate}])
