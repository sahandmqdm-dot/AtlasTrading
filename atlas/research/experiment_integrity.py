"""Deterministic experiment fingerprints for research reproducibility.

This module is deliberately read-only: it fingerprints experiment inputs and does
not tune parameters, run strategies, or enable exchange execution.
"""
from __future__ import annotations


import hashlib
import json
from dataclasses import dataclass, field
from typing import Any



def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)



def sha256_json(value: Any) -> str:
    """Return a stable SHA-256 digest for JSON-compatible data."""
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()



@dataclass(frozen=True)
class ExperimentIdentity:
    model_version: str
    strategy_version: str
    dataset_id: str
    dataset_hash: str
    feature_version: str
    parameters: dict[str, Any]
    validation_method: str
    cost_model: str
    _parameters_snapshot: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        for name in (
            "model_version", "strategy_version", "dataset_id", "dataset_hash",
            "feature_version", "validation_method", "cost_model",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if len(self.dataset_hash) != 64 or any(
            ch not in "0123456789abcdef" for ch in self.dataset_hash.lower()
        ):
            raise ValueError("dataset_hash must be a 64-character SHA-256 hex digest")
        if not isinstance(self.parameters, dict):
            raise ValueError("parameters must be a dictionary")
        # Snapshot canonical JSON so caller mutation cannot alter this identity.
        snapshot = _canonical_json(self.parameters)
        object.__setattr__(self, "_parameters_snapshot", snapshot)

    @property
    def parameter_hash(self) -> str:
        return hashlib.sha256(self._parameters_snapshot.encode("utf-8")).hexdigest()

    @property
    def fingerprint(self) -> str:
        """Fingerprint all experiment inputs; results are intentionally excluded."""
        payload = {
            "model_version": self.model_version,
            "strategy_version": self.strategy_version,
            "dataset_id": self.dataset_id,
            "dataset_hash": self.dataset_hash.lower(),
            "feature_version": self.feature_version,
            "parameters": json.loads(self._parameters_snapshot),
            "validation_method": self.validation_method,
            "cost_model": self.cost_model,
        }
        return sha256_json(payload)
