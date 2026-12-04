import numpy as np
import pandas as pd
from atlas.analysis.indicators import analyze_indicators
from atlas.analysis.fusion import fuse_indicators
from atlas.analysis.divergence import detect_rsi_divergence

def test_fusion_score_bounded_and_advisory():
    c=np.linspace(100,180,100); frame=pd.DataFrame({'close':c,'high':c*1.01,'low':c*.99})
    f=fuse_indicators(analyze_indicators(frame))
    assert -100<=f.score<=100 and f.advisory_only
    assert 'volatility_factor' in f.components

def test_divergence_empty_on_monotonic_data():
    c=np.linspace(100,160,100); frame=pd.DataFrame({'close':c,'high':c*1.01,'low':c*.99})
    rsi=pd.Series(np.linspace(40,80,100))
    assert detect_rsi_divergence(frame,rsi)==()

def test_divergence_requires_aligned_input():
    frame=pd.DataFrame({'high':[2,3,4,3,2],'low':[1,1,1,1,1],'close':[1,2,3,2,1]})
    assert detect_rsi_divergence(frame,pd.Series([40,50,60,50,40]),left=1,right=1)==()

def test_rsi_series_builder_handles_flat_and_trends():
    from atlas.analysis.divergence import calculate_rsi_series
    assert calculate_rsi_series(pd.Series([100.0]*40)).iloc[-1]==50
    assert calculate_rsi_series(pd.Series(np.linspace(100,160,50))).iloc[-1]==100

def test_rsi_series_rejects_invalid_values():
    from atlas.analysis.divergence import calculate_rsi_series
    import pytest
    with pytest.raises(ValueError): calculate_rsi_series(pd.Series([1,2,float('nan'),3]))
