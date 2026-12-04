"""Advisory-only AI scorecard and vote-conflict diagnostics."""
from __future__ import annotations
from dataclasses import dataclass
from math import sqrt, isfinite
from random import Random
from typing import Iterable


@dataclass(frozen=True, slots=True)
class AgentScore:
    agent: str
    samples: int
    time_blocks: int
    block_accuracy: float | None
    accuracy: float | None
    brier: float | None
    mean_confidence: float | None
    mean_forward_return: float | None
    lower_95: float | None
    eligible_for_rank: bool
    rank: int | None
    bootstrap_lower_95: float | None = None
    bootstrap_upper_95: float | None = None
    bootstrap_probability_above_50: float | None = None
    bootstrap_status: str = "UNAVAILABLE"


def _wilson_lower(wins: float, n: int, z: float = 1.96) -> float:
    if n <= 0:
        return 0.0
    p = wins / n
    den = 1 + z * z / n
    center = p + z * z / (2 * n)
    margin = z * sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    return max(0.0, (center - margin) / den)



def _moving_block_bootstrap(day_values: dict[int, float], *, block_length: int = 3,
                            resamples: int = 2000, seed: int = 0,
                            minimum_days: int = 30) -> dict:
    """Bootstrap a daily mean using contiguous UTC-day blocks only.

    Integer keys are UTC epoch-day numbers. Missing calendar days split runs;
    no sampled block may bridge a gap. This estimates uncertainty under local
    serial dependence, not independence or strategy profitability.
    """
    if len(day_values) < minimum_days:
        return {"status": "INSUFFICIENT_DAYS", "days": len(day_values),
                "block_length": block_length, "resamples": 0,
                "lower_95": None, "upper_95": None, "probability_above_50": None}
    days = sorted(day_values)
    runs: list[list[int]] = []
    current: list[int] = []
    for day in days:
        if current and day != current[-1] + 1:
            runs.append(current)
            current = []
        current.append(day)
    if current:
        runs.append(current)
    windows = [run[i:i + block_length] for run in runs
               for i in range(max(0, len(run) - block_length + 1))]
    if not windows:
        return {"status": "NO_CONTIGUOUS_BLOCKS", "days": len(days),
                "block_length": block_length, "resamples": 0,
                "lower_95": None, "upper_95": None, "probability_above_50": None}
    rng = Random(seed)
    n = len(days)
    estimates: list[float] = []
    for _ in range(resamples):
        sampled: list[float] = []
        while len(sampled) < n:
            window = rng.choice(windows)
            sampled.extend(float(day_values[d]) for d in window)
        estimates.append(sum(sampled[:n]) / n)
    estimates.sort()
    low = estimates[max(0, int(0.025 * (resamples - 1)))]
    high = estimates[min(resamples - 1, int(0.975 * (resamples - 1)))]
    probability = sum(value > 0.5 for value in estimates) / resamples
    return {"status": "OK", "days": n, "block_length": block_length,
            "resamples": resamples, "lower_95": low, "upper_95": high,
            "probability_above_50": probability,
            "contiguous_runs": len(runs), "candidate_blocks": len(windows)}


def build_scorecard(rows: Iterable[dict], *, minimum_samples: int = 100,
                    minimum_time_blocks: int = 1, bootstrap_block_length: int = 3,
                    bootstrap_resamples: int = 2000) -> dict:
    """Build a scorecard from resolved directional journal rows, not PnL."""
    if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 1:
        raise ValueError("minimum_samples must be positive integer")
    if (isinstance(minimum_time_blocks, bool) or
            not isinstance(minimum_time_blocks, int) or minimum_time_blocks < 1):
        raise ValueError("minimum_time_blocks must be positive integer")
    if isinstance(bootstrap_block_length, bool) or not isinstance(bootstrap_block_length, int) or not 1 <= bootstrap_block_length <= 30:
        raise ValueError("bootstrap_block_length must be an integer in 1..30")
    if isinstance(bootstrap_resamples, bool) or not isinstance(bootstrap_resamples, int) or not 200 <= bootstrap_resamples <= 20000:
        raise ValueError("bootstrap_resamples must be an integer in 200..20000")
    groups: dict[str, list[dict]] = {}
    for row_index, row in enumerate(rows):
        agent = row.get("agent")
        score = row.get("directional_score")
        confidence = row.get("confidence")
        forward_return = row.get("forward_return")
        if not isinstance(agent, str) or not agent.strip():
            raise ValueError("invalid agent")
        if score not in (0, 0.0, 1, 1.0):
            continue
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("invalid confidence")
        if isinstance(forward_return, bool) or not isinstance(forward_return, (int, float)) or not isfinite(forward_return):
            raise ValueError("invalid forward return")
        # A caller with no block metadata gets row-level blocks for backwards-
        # compatible generic scoring. Journal-backed scoring supplies a UTC-day
        # block shared across assets and all intraday forecasts.
        cluster = row.get("independence_cluster")
        if cluster is None:
            cluster = f"__row_{row_index}"
        row = dict(row)
        row["_cluster_key"] = str(cluster)
        groups.setdefault(agent, []).append(row)
    prepared = []
    for name, items in groups.items():
        n = len(items)
        block_groups: dict[str, list[float]] = {}
        for item in items:
            block_groups.setdefault(item["_cluster_key"], []).append(float(item["directional_score"]))
        block_accuracies = [sum(values) / len(values) for values in block_groups.values()]
        time_blocks = len(block_accuracies)
        block_accuracy = sum(block_accuracies) / time_blocks
        # Keep fractional block successes. Rounding block accuracy to an
        # integer number of wins would distort the confidence bound whenever
        # a UTC day contains a mix of correct and incorrect forecasts.
        block_wins = block_accuracy * time_blocks
        day_values: dict[int, list[float]] = {}
        day_keys_valid = True
        for item in items:
            try:
                day_key = int(item["_cluster_key"])
            except (TypeError, ValueError):
                day_keys_valid = False
                break
            day_values.setdefault(day_key, []).append(float(item["directional_score"]))
        bootstrap = (_moving_block_bootstrap(
            {day: sum(values) / len(values) for day, values in day_values.items()},
            block_length=bootstrap_block_length, resamples=bootstrap_resamples,
            seed=sum(ord(ch) for ch in name) + 17 * time_blocks)
            if day_keys_valid else {"status": "NON_CALENDAR_CLUSTER_KEYS", "days": 0,
                "block_length": bootstrap_block_length, "resamples": 0,
                "lower_95": None, "upper_95": None, "probability_above_50": None})
        wins = sum(float(x["directional_score"]) for x in items)
        accuracy = wins / n
        brier = sum((float(x["confidence"]) - float(x["directional_score"])) ** 2 for x in items) / n
        prepared.append({"agent": name, "samples": n, "time_blocks": time_blocks,
            "accuracy": accuracy, "block_accuracy": block_accuracy, "brier": brier,
            "mean_confidence": sum(float(x["confidence"]) for x in items) / n,
            "mean_forward_return": sum(float(x["forward_return"]) for x in items) / n,
            "lower_95": _wilson_lower(block_wins, time_blocks),
            "bootstrap": bootstrap,
            "eligible_for_rank": n >= minimum_samples and time_blocks >= minimum_time_blocks})
    eligible = sorted((x for x in prepared if x["eligible_for_rank"]), key=lambda x: (-x["lower_95"], x["brier"], x["agent"]))
    rank_by_name = {x["agent"]: i + 1 for i, x in enumerate(eligible)}
    scores = [AgentScore(x["agent"], x["samples"], x["time_blocks"],
        round(x["block_accuracy"], 4), round(x["accuracy"], 4), round(x["brier"], 4),
        round(x["mean_confidence"], 4), round(x["mean_forward_return"], 8), round(x["lower_95"], 4),
        x["eligible_for_rank"], rank_by_name.get(x["agent"]),
        round(x["bootstrap"]["lower_95"], 4) if x["bootstrap"].get("lower_95") is not None else None,
        round(x["bootstrap"]["upper_95"], 4) if x["bootstrap"].get("upper_95") is not None else None,
        round(x["bootstrap"]["probability_above_50"], 4) if x["bootstrap"].get("probability_above_50") is not None else None,
        x["bootstrap"]["status"]) for x in sorted(prepared, key=lambda x: x["agent"])]
    return {"scores": scores, "ranked_agents": len(eligible), "minimum_samples": minimum_samples,
        "minimum_time_blocks": minimum_time_blocks,
        "bootstrap": {"method": "moving blocks over contiguous UTC calendar days", "block_length_days": bootstrap_block_length, "resamples": bootstrap_resamples, "minimum_days": 30, "ranking_uses_bootstrap": False},
        "scope": "advisory forecast diagnostics only; not strategy profitability or execution permission"}



def conflict_report(votes: Iterable[dict]) -> dict:
    """Summarize directional disagreement; confidence is descriptive only."""
    valid = []
    for vote in votes:
        side = vote.get("side")
        confidence = vote.get("confidence")
        if side not in ("LONG", "SHORT", "HOLD"):
            raise ValueError("invalid side")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("invalid confidence")
        valid.append((side, float(confidence)))
    directional = [v for v in valid if v[0] in ("LONG", "SHORT")]
    longs = sum(v[0] == "LONG" for v in directional)
    shorts = len(directional) - longs
    n = len(directional)
    if n == 0:
        side, agreement = "NONE", 0.0
    elif longs == shorts:
        side, agreement = "MIXED", 0.0
    else:
        side = "LONG" if longs > shorts else "SHORT"
        agreement = max(longs, shorts) / n
    conflict = "HIGH" if n and longs and shorts and min(longs, shorts) / n >= 0.4 else ("MEDIUM" if longs and shorts else "LOW")
    return {"total_agents": len(valid), "directional_agents": n, "long_votes": longs, "short_votes": shorts,
        "consensus_side": side, "agreement_ratio": round(agreement, 4),
        "mean_confidence": round(sum(v[1] for v in directional) / n, 4) if n else None,
        "conflict_level": conflict,
        "scope": "vote diagnostics only; confidence is not calibrated and votes do not trigger trades"}
