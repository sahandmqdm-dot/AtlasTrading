from atlas.analysis.consensus_independence import audit_consensus_stability


def test_stability_switch_rate_and_longest_streak():
    report = audit_consensus_stability(["LONG", "LONG", "HOLD", "SHORT", "SHORT", "LONG"])
    assert report.total_bars == 6
    assert report.directional_bars == 5
    assert report.side_switches == 2
    assert report.longest_directional_streak == 2
    assert report.switch_rate == 0.5


def test_recent_stability_handles_hold_bars_and_window():
    report = audit_consensus_stability(
        ["LONG", "HOLD", "LONG", "SHORT", "SHORT", "HOLD"], recent_window=4
    )
    assert report.recent_directional_bars == 3
    assert report.recent_dominant_side == "SHORT"
    assert report.recent_stability_score == round(2 / 3, 4)


def test_stability_empty_and_validation():
    import pytest

    empty = audit_consensus_stability([])
    assert empty.total_bars == 0
    assert empty.recent_dominant_side == "NONE"
    with pytest.raises(ValueError, match="positive integer"):
        audit_consensus_stability(["LONG"], recent_window=0)
    with pytest.raises(ValueError, match="only LONG"):
        audit_consensus_stability(["BUY"])
