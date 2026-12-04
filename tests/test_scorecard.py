import pytest
from atlas.ai.scorecard import build_scorecard, conflict_report


def _row(agent, score, confidence=.7, ret=.01):
    return {'agent':agent,'directional_score':score,'confidence':confidence,'forward_return':ret}


def test_scorecard_hides_rank_until_minimum_sample():
    result=build_scorecard([_row('weak',0) for _ in range(4)]+[_row('good',1) for _ in range(5)],minimum_samples=5)
    by={x.agent:x for x in result['scores']}
    assert by['good'].rank==1 and by['good'].eligible_for_rank
    assert by['weak'].rank is None and not by['weak'].eligible_for_rank
    assert result['scope'].startswith('advisory')


def test_scorecard_tie_break_brier_and_validation():
    result=build_scorecard([_row('a',1,.8),_row('b',1,.5)],minimum_samples=2)
    assert result['scores'][0].agent=='a'
    with pytest.raises(ValueError): build_scorecard([],minimum_samples=0)
    with pytest.raises(ValueError): build_scorecard([_row('a',1,float('nan'))])


def test_conflict_report_and_hold_handling():
    result=conflict_report([{'side':'LONG','confidence':.8},{'side':'SHORT','confidence':.6},{'side':'HOLD','confidence':0}])
    assert result['consensus_side']=='MIXED'
    assert result['conflict_level']=='HIGH'
    assert result['directional_agents']==2
    assert conflict_report([{'side':'HOLD','confidence':0}])['consensus_side']=='NONE'


def test_conflict_rejects_bad_votes():
    with pytest.raises(ValueError): conflict_report([{'side':'BUY','confidence':1}])


def test_default_rank_threshold_is_conservative_100():
    result = build_scorecard([_row('agent', 1) for _ in range(30)])
    score = result['scores'][0]
    assert result['minimum_samples'] == 100
    assert score.rank is None and not score.eligible_for_rank


def test_rank_orders_by_wilson_lower_bound_and_brier_tiebreak():
    # Equal accuracy but stronger confidence calibration should win the tie.
    a = [_row('a', 1, .9) for _ in range(100)]
    b = [_row('b', 1, .99) for _ in range(100)]
    result = build_scorecard(a + b, minimum_samples=100)
    assert next(x for x in result['scores'] if x.agent == 'b').rank == 1
    assert next(x for x in result['scores'] if x.agent == 'a').rank == 2


def test_clustered_scorecard_uses_unique_market_times_for_confidence():
    rows = []
    for cluster in range(10):
        for _ in range(10):
            row = _row('agent', 1)
            row['independence_cluster'] = f'candle-{cluster}'
            rows.append(row)
    result = build_scorecard(rows, minimum_samples=100, minimum_time_blocks=10)
    score = result['scores'][0]
    assert score.samples == 100
    assert score.time_blocks == 10
    assert score.block_accuracy == 1.0
    assert score.eligible_for_rank
    assert score.lower_95 < 0.8


def test_cluster_gate_blocks_many_rows_from_few_candles():
    rows = []
    for cluster in range(5):
        for _ in range(20):
            row = _row('agent', 1)
            row['independence_cluster'] = cluster
            rows.append(row)
    score = build_scorecard(rows, minimum_samples=100, minimum_time_blocks=10)['scores'][0]
    assert score.samples == 100
    assert score.time_blocks == 5
    assert not score.eligible_for_rank
    assert score.rank is None


def test_block_wilson_bound_preserves_fractional_daily_accuracy():
    rows = []
    # Every daily block contains 3 correct out of 4 predictions (75%).
    for day in range(30):
        for score in (1, 1, 1, 0):
            row = _row('agent', score)
            row['independence_cluster'] = f'day-{day}'
            rows.append(row)
    result = build_scorecard(rows, minimum_samples=100, minimum_time_blocks=30)
    score = result['scores'][0]
    assert score.samples == 120
    assert score.time_blocks == 30
    assert score.block_accuracy == .75
    # Wilson bound for 22.5/30 fractional block successes; a rounded 23/30
    # would produce a slightly but systematically more optimistic bound.
    from atlas.ai.scorecard import _wilson_lower
    assert score.lower_95 == round(_wilson_lower(22.5, 30), 4)
    assert score.lower_95 < round(_wilson_lower(23, 30), 4)


def test_moving_block_bootstrap_is_deterministic_for_contiguous_utc_days():
    from atlas.ai.scorecard import _moving_block_bootstrap
    values = {day: (0.75 if day % 4 else 0.25) for day in range(21000, 21040)}
    first = _moving_block_bootstrap(values, block_length=3, resamples=500, seed=7)
    second = _moving_block_bootstrap(values, block_length=3, resamples=500, seed=7)
    assert first == second
    assert first['status'] == 'OK'
    assert first['days'] == 40
    assert first['candidate_blocks'] == 38
    assert 0 <= first['lower_95'] <= first['upper_95'] <= 1


def test_moving_block_bootstrap_never_bridges_missing_calendar_days():
    from atlas.ai.scorecard import _moving_block_bootstrap
    # Two 15-day runs separated by a missing day: only 13 windows per run.
    values = {day: .7 for day in range(30000, 30015)}
    values.update({day: .6 for day in range(30016, 30031)})
    result = _moving_block_bootstrap(values, block_length=3, resamples=300, seed=11)
    assert result['status'] == 'OK'
    assert result['contiguous_runs'] == 2
    assert result['candidate_blocks'] == 26


def test_scorecard_exposes_bootstrap_without_changing_rank_policy():
    rows = []
    for day in range(21000, 21040):
        for score in (1, 1, 0, 1):
            row = _row('agent', score)
            row['independence_cluster'] = str(day)
            rows.append(row)
    result = build_scorecard(rows, minimum_samples=100, minimum_time_blocks=30, bootstrap_resamples=300)
    score = result['scores'][0]
    assert score.bootstrap_status == 'OK'
    assert score.bootstrap_lower_95 is not None
    assert score.bootstrap_upper_95 is not None
    assert score.bootstrap_probability_above_50 is not None
    assert score.rank is not None  # Existing Wilson/Brier ranking remains unchanged.
    assert result['bootstrap']['ranking_uses_bootstrap'] is False
