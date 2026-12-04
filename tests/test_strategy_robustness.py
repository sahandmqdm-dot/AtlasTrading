import pytest
from atlas.research.strategy_robustness import SurfacePoint, evaluate_parameter_surface


def grid(value_fn):
    return [SurfacePoint(atr, rr, value_fn(atr, rr), 35, 4.0)
            for atr in (1.4, 1.6, 1.8, 2.0, 2.2, 2.4, 2.6)
            for rr in (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5)]


def test_stable_plateau_outranks_isolated_high_peak():
    points=grid(lambda a,r: 4.0)
    points=[SurfacePoint(p.atr_multiple,p.reward_risk,25.0 if (p.atr_multiple,p.reward_risk)==(2.0,1.75) else p.net_return_pct,p.trade_count,p.max_drawdown_pct) for p in points]
    report=evaluate_parameter_surface(points)
    assert report.status=='ROBUST_CANDIDATE'
    assert report.best_point != next(p for p in points if p.net_return_pct==25)
    assert report.robust_score >= 65


def test_insufficient_evidence_blocks():
    report=evaluate_parameter_surface(grid(lambda a,r: 1)[:4])
    assert report.status=='INSUFFICIENT_EVIDENCE'
    assert report.robust_score==0


@pytest.mark.parametrize('bad',[-1,0,1.0,True])
def test_minimum_trades_validation(bad):
    with pytest.raises(ValueError):
        evaluate_parameter_surface(grid(lambda a,r: 1),minimum_trades=bad)


def test_duplicate_coordinate_rejected():
    p=SurfacePoint(1.5,1.2,1.0,20)
    with pytest.raises(ValueError,match='duplicate'):
        evaluate_parameter_surface([p,p,p])


def test_invalid_surface_values_rejected():
    p=SurfacePoint(1.5,1.2,float('nan'),20)
    with pytest.raises(ValueError,match='finite'):
        evaluate_parameter_surface([p,SurfacePoint(1.8,1.2,1,20),SurfacePoint(2.2,1.2,1,20)])
