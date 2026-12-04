import json

from scripts.android.run_agent_replay import clean


def test_non_finite_replay_metrics_become_json_null_with_strict_json():
    payload = {
        "profit_factor": float("inf"),
        "sharpe": float("nan"),
        "impact": float("-inf"),
        "trade_count": 1,
    }
    encoded = json.dumps(clean(payload), allow_nan=False)
    assert json.loads(encoded) == {
        "profit_factor": None,
        "sharpe": None,
        "impact": None,
        "trade_count": 1,
    }
