import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from atlas.market_data.sentiment import (
    AlternativeMeSentimentProvider,
    SentimentDataError,
)


def _response(payload):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
    return response


def test_global_fear_greed_normalizes_score_and_marks_scope():
    now = int(datetime.now(UTC).timestamp())
    payload = {"data": [{"value": "75", "value_classification": "Greed", "timestamp": str(now)}]}
    with patch("atlas.market_data.sentiment.urlopen", return_value=_response(payload)):
        observation = AlternativeMeSentimentProvider().fetch_latest()
    assert observation.value == 75
    assert observation.normalized_score == pytest.approx(0.5)
    assert observation.scope == "global_crypto_market"


def test_stale_global_sentiment_fails_closed():
    payload = {"data": [{"value": "20", "value_classification": "Fear", "timestamp": "1000000000"}]}
    with patch("atlas.market_data.sentiment.urlopen", return_value=_response(payload)):
        with pytest.raises(SentimentDataError, match="stale"):
            AlternativeMeSentimentProvider().fetch_latest(max_age_seconds=60)
