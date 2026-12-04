from atlas.safety import Decision, evaluate_data_quality, live_execution_check


def test_live_execution_is_always_blocked():
    result = live_execution_check()
    assert result.allowed is False
    assert result.decision == Decision.REJECT


def test_mock_data_cannot_authorize_signal():
    result = evaluate_data_quality(
        is_valid=True,
        is_stale=False,
        is_supported=True,
        source_is_mock=True,
    )
    assert result.allowed is False
    assert result.decision == Decision.HOLD


def test_stale_data_fails_closed():
    result = evaluate_data_quality(
        is_valid=True,
        is_stale=True,
        is_supported=True,
    )
    assert result.allowed is False
