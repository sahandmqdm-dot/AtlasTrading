import pytest

from atlas.research.experiment_integrity import ExperimentIdentity, sha256_json


@pytest.fixture
def identity():
    return ExperimentIdentity(
        model_version="atlas-v6",
        strategy_version="momentum-v3",
        dataset_id="BTC-15m",
        dataset_hash="a" * 64,
        feature_version="fv-4",
        parameters={"rsi": 14, "threshold": 0.6},
        validation_method="walk_forward",
        cost_model="realistic-v2",
    )


def test_fingerprint_stable_for_parameter_key_order(identity):
    reordered = ExperimentIdentity(
        model_version="atlas-v6", strategy_version="momentum-v3",
        dataset_id="BTC-15m", dataset_hash="a" * 64,
        feature_version="fv-4", parameters={"threshold": 0.6, "rsi": 14},
        validation_method="walk_forward", cost_model="realistic-v2",
    )
    assert identity.fingerprint == reordered.fingerprint
    assert identity.parameter_hash == reordered.parameter_hash



@pytest.mark.parametrize("field,value", [
    ("dataset_hash", "bad"),
    ("model_version", ""),
    ("cost_model", " "),
])
def test_invalid_identity_rejected(identity, field, value):
    values = {k: v for k, v in identity.__dict__.items() if not k.startswith("_")}
    values[field] = value
    with pytest.raises(ValueError):
        ExperimentIdentity(**values)



def test_fingerprint_changes_when_any_input_changes(identity):
    altered = ExperimentIdentity(
        model_version=identity.model_version,
        strategy_version=identity.strategy_version,
        dataset_id=identity.dataset_id,
        dataset_hash="b" * 64,
        feature_version=identity.feature_version,
        parameters=identity.parameters,
        validation_method=identity.validation_method,
        cost_model=identity.cost_model,
    )
    assert identity.fingerprint != altered.fingerprint


def test_non_json_and_nonfinite_parameters_rejected(identity):
    with pytest.raises((TypeError, ValueError)):
        sha256_json({"x": float("nan")})
    values = {k: v for k, v in identity.__dict__.items() if not k.startswith("_")}
    values["parameters"] = {"callable": lambda: None}
    with pytest.raises(TypeError):
        ExperimentIdentity(**values)


def test_identity_parameter_snapshot_is_not_changed_by_mutation():
    params = {"nested": {"thresholds": [0.2, 0.8]}}
    identity = ExperimentIdentity(
        model_version="m1", strategy_version="s1", dataset_id="d1",
        dataset_hash="a" * 64, feature_version="f1", parameters=params,
        validation_method="wf", cost_model="c1",
    )
    before_fingerprint = identity.fingerprint
    before_parameter_hash = identity.parameter_hash
    params["nested"]["thresholds"][0] = 0.99
    identity.parameters["nested"]["thresholds"].append(1.0)
    assert identity.fingerprint == before_fingerprint
    assert identity.parameter_hash == before_parameter_hash
