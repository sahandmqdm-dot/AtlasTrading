"""Robust consensus across independently audited source groups."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from statistics import median

from .models import ClockObservation


def build_consensus(
    observations: Sequence[ClockObservation], *, now: datetime | None = None,
    max_age_seconds: float = 60.0, minimum_independent_groups: int = 2,
    outlier_floor_ms: float = 25.0, mad_multiplier: float = 4.0,
) -> dict:
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if max_age_seconds <= 0 or minimum_independent_groups < 2:
        raise ValueError("invalid consensus policy")
    valid, rejected = [], []
    seen = set()
    for item in observations:
        try:
            stamp = datetime.fromisoformat(item.observed_at.replace("Z", "+00:00"))
            age = (current.astimezone(UTC) - stamp.astimezone(UTC)).total_seconds()
        except (ValueError, TypeError):
            rejected.append({"source_id": item.source_id, "reason": "INVALID_TIME"})
            continue
        if not item.independence_verified:
            rejected.append(
                {"source_id": item.source_id, "reason": "SOURCE_INDEPENDENCE_UNVERIFIED"}
            )
        elif item.status != "MEASURED":
            rejected.append({"source_id": item.source_id, "reason": "SOURCE_NOT_MEASURED"})
        elif age < 0:
            rejected.append({"source_id": item.source_id, "reason": "FUTURE_OBSERVATION"})
        elif age > max_age_seconds:
            rejected.append({"source_id": item.source_id, "reason": "STALE_OBSERVATION"})
        elif item.independence_group in seen:
            rejected.append({"source_id": item.source_id, "reason": "CORRELATED_GROUP_DUPLICATE"})
        else:
            valid.append(item)
            seen.add(item.independence_group)
    if not valid:
        return {"status": "NO_QUORUM", "offset_ms": None, "uncertainty_ms": None,
                "independent_groups": 0, "accepted_sources": [], "rejected_sources": rejected}
    center = median([item.offset_ms for item in valid])
    deviations = [abs(item.offset_ms - center) for item in valid]
    mad = median(deviations)
    cutoff = max(outlier_floor_ms, mad * mad_multiplier)
    inliers = [item for item in valid if abs(item.offset_ms - center) <= cutoff]
    outlier_ids = {item.source_id for item in valid if item not in inliers}
    rejected.extend({"source_id": sid, "reason": "OFFSET_OUTLIER"} for sid in sorted(outlier_ids))
    groups = {item.independence_group for item in inliers}
    if len(groups) < minimum_independent_groups:
        return {"status": "NO_QUORUM", "offset_ms": None, "uncertainty_ms": None,
                "independent_groups": len(groups),
                "accepted_sources": [item.source_id for item in inliers],
                "rejected_sources": rejected, "offset_mad_ms": round(mad, 3)}
    offset = median([item.offset_ms for item in inliers])
    uncertainty = max(item.uncertainty_ms + abs(item.offset_ms - offset) for item in inliers)
    return {"status": "CONSENSUS", "offset_ms": round(offset, 3),
            "uncertainty_ms": round(uncertainty, 3), "offset_mad_ms": round(mad, 3),
            "independent_groups": len(groups),
            "accepted_sources": [item.source_id for item in inliers],
            "rejected_sources": rejected}
