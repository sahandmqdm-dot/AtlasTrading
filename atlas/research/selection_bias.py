"""Research-only multiple-testing and Probability of Backtest Overfitting diagnostics.

CSCV expects equally spaced, non-overlapping period returns for each candidate.
It is a diagnostic, not a strategy approval or a trading signal.
"""
from __future__ import annotations

from itertools import combinations
from math import isfinite, log
from statistics import fmean
from typing import Mapping, Sequence


def _finite_probability(value: object) -> float:
    if isinstance(value, bool):
        raise ValueError("p-values must be finite numbers in [0, 1]")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("p-values must be finite numbers in [0, 1]") from exc
    if not isfinite(number) or not 0.0 <= number <= 1.0:
        raise ValueError("p-values must be finite numbers in [0, 1]")
    return number


def adjust_pvalues(p_values: Mapping[str, float]) -> dict[str, object]:
    """Return raw, Bonferroni, and Holm step-down adjusted p-values."""
    if not isinstance(p_values, Mapping) or not p_values:
        raise ValueError("p_values must be a non-empty mapping")
    cleaned = {str(name): _finite_probability(value) for name, value in p_values.items()}
    if any(not name for name in cleaned):
        raise ValueError("test names must be non-empty")
    count = len(cleaned)
    bonferroni = {name: min(1.0, value * count) for name, value in cleaned.items()}
    ordered = sorted(cleaned.items(), key=lambda item: (item[1], item[0]))
    holm_values: dict[str, float] = {}
    running_max = 0.0
    for index, (name, value) in enumerate(ordered):
        adjusted = min(1.0, (count - index) * value)
        running_max = max(running_max, adjusted)
        holm_values[name] = running_max
    return {
        "status": "RESEARCH_ONLY",
        "test_count": count,
        "raw_p_values": cleaned,
        "bonferroni_adjusted": bonferroni,
        "holm_adjusted": holm_values,
        "warning": "Corrections address family-wise error under the stated test family; they do not fix data leakage, dependence, or poor experiment design.",
    }


def probability_of_backtest_overfitting(
    period_returns: Mapping[str, Sequence[float]], *, max_combinations: int = 10000
) -> dict[str, object]:
    """Estimate PBO with CSCV on equal-length chronological period returns.

    Each split assigns half the periods to IS and the complement to OOS.
    The strategy with the highest IS arithmetic mean is selected; its OOS
    cross-sectional rank yields lambda. PBO is the fraction lambda <= 0.
    """
    if not isinstance(period_returns, Mapping) or len(period_returns) < 2:
        raise ValueError("at least two candidate strategies are required")
    if isinstance(max_combinations, bool) or not isinstance(max_combinations, int) or max_combinations < 1:
        raise ValueError("max_combinations must be a positive integer")
    cleaned: dict[str, list[float]] = {}
    for raw_name, raw_values in period_returns.items():
        name = str(raw_name)
        if not name or isinstance(raw_values, (str, bytes)):
            raise ValueError("strategy names and return sequences must be valid")
        values: list[float] = []
        for raw in raw_values:
            if isinstance(raw, bool):
                raise ValueError("period returns must be finite numeric values")
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("period returns must be finite numeric values") from exc
            if not isfinite(value):
                raise ValueError("period returns must be finite")
            values.append(value)
        cleaned[name] = values
    lengths = {len(values) for values in cleaned.values()}
    if len(lengths) != 1:
        raise ValueError("all strategies must have equal period counts")
    periods = lengths.pop()
    if periods < 8 or periods % 2:
        raise ValueError("CSCV requires an even number of periods >= 8")
    split_count = periods // 2
    total_splits = _combination_count(periods, split_count)
    if total_splits > max_combinations:
        raise ValueError("CSCV split count exceeds max_combinations; increase the limit explicitly")

    names = sorted(cleaned)
    lambdas: list[float] = []
    selected_counts = {name: 0 for name in names}
    for in_sample_indices in combinations(range(periods), split_count):
        in_set = set(in_sample_indices)
        out_indices = [i for i in range(periods) if i not in in_set]
        in_scores = {name: fmean(cleaned[name][i] for i in in_sample_indices) for name in names}
        selected = max(names, key=lambda name: (in_scores[name], name))
        selected_counts[selected] += 1
        out_scores = {name: fmean(cleaned[name][i] for i in out_indices) for name in names}
        selected_score = out_scores[selected]
        less = sum(score < selected_score for score in out_scores.values())
        equal = sum(score == selected_score for score in out_scores.values())
        # Mid-rank, with omega strictly inside (0, 1).
        rank = less + (equal + 1) / 2
        omega = rank / (len(names) + 1)
        lambdas.append(log(omega / (1.0 - omega)))

    pbo = sum(value <= 0.0 for value in lambdas) / len(lambdas)
    ordered = sorted(lambdas)
    return {
        "status": "RESEARCH_ONLY",
        "method": "CSCV",
        "candidate_count": len(names),
        "period_count": periods,
        "split_count": len(lambdas),
        "pbo_estimate": round(pbo, 6),
        "median_lambda": round(ordered[len(ordered) // 2], 6),
        "selected_in_sample_counts": selected_counts,
        "interpretation": "Higher PBO indicates greater selection-overfit risk; this estimate is sensitive to period definition and candidate universe.",
        "warning": "CSCV assumes comparable period returns and a defensible candidate set. It is not a forecast and does not establish profitability.",
    }


def _combination_count(n: int, k: int) -> int:
    from math import comb
    return comb(n, k)
