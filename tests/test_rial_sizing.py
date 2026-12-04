from decimal import Decimal

import pytest

from atlas.market_data.rial_sizing import estimate_rial_spot_buy


def test_rial_budget_converts_toman_to_rial_and_estimates_zec_quantity():
    result = estimate_rial_spot_buy(1_000_000, 2_500_000)
    assert result.budget_rial == Decimal("10000000")
    assert result.quantity == Decimal("4")
    assert result.estimated_cost_rial == Decimal("10000000")
    assert result.remaining_rial == 0


@pytest.mark.parametrize(
    "budget,ask", [(0, 10), (-1, 10), (10, 0), (10, -1), ("NaN", 10), (10, "Infinity")]
)
def test_rial_estimator_rejects_non_positive_or_non_finite_values(budget, ask):
    with pytest.raises(ValueError):
        estimate_rial_spot_buy(budget, ask)
