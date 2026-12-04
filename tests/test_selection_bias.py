import pytest
from atlas.research.selection_bias import adjust_pvalues, probability_of_backtest_overfitting


def test_holm_adjustment_is_monotonic_and_bonferroni_is_bounded():
    result = adjust_pvalues({'a': 0.01, 'b': 0.04, 'c': 0.03})
    assert result['holm_adjusted'] == {'a': 0.03, 'c': 0.06, 'b': 0.06}
    assert result['bonferroni_adjusted']['b'] == 0.12
    assert all(0 <= p <= 1 for p in result['bonferroni_adjusted'].values())


def test_invalid_pvalues_rejected():
    for value in (float('nan'), float('inf'), -0.1, 1.1, True):
        with pytest.raises(ValueError):
            adjust_pvalues({'bad': value})


def test_cscv_returns_deterministic_pbo_report():
    data = {
        'stable': [0.02, 0.01, 0.03, 0.02, 0.01, 0.02, 0.03, 0.01],
        'noisy': [0.10, -0.08, 0.09, -0.07, 0.11, -0.09, 0.08, -0.06],
        'weak': [-0.01, 0.00, -0.02, 0.01, -0.01, 0.00, -0.02, 0.01],
    }
    first = probability_of_backtest_overfitting(data)
    second = probability_of_backtest_overfitting(data)
    assert first == second
    assert first['method'] == 'CSCV'
    assert first['split_count'] == 70
    assert 0 <= first['pbo_estimate'] <= 1


def test_cscv_rejects_misaligned_or_oversized_inputs():
    with pytest.raises(ValueError):
        probability_of_backtest_overfitting({'a': [1] * 8, 'b': [1] * 7})
    with pytest.raises(ValueError):
        probability_of_backtest_overfitting({'a': [1] * 7, 'b': [2] * 7})
    with pytest.raises(ValueError):
        probability_of_backtest_overfitting({'a': [1] * 8, 'b': [2] * 8}, max_combinations=10)
