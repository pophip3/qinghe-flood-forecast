"""敏感性及异参同效计算检查。"""
import pandas as pd
import numpy as np
from xaj_model import PARAM_NAMES, load_params
from analysis_peak_equifinality import (
    TRAIN_NAMES, load_training_data, compute_peak_sensitivity, assess_equifinality,
    ROOT,
)


def test_analysis_uses_training_events_only():
    data = load_training_data()
    assert TRAIN_NAMES == ('event1', 'event2', 'event3')
    assert set(data) == set(TRAIN_NAMES)


def test_peak_sensitivity_covers_16_parameters():
    data = load_training_data()
    prm = load_params(ROOT / 'params_calibrated.csv')
    result = compute_peak_sensitivity(data, prm, 0.05)
    assert len(result) == 16
    assert set(result['参数']) == set(PARAM_NAMES)


def test_multistart_hydrographs_are_consistent():
    data = load_training_data()
    table = pd.read_csv(ROOT / 'params_multistart.csv')
    variants = {
        f'seed{seed}': dict(zip(PARAM_NAMES, table.loc[table['方案'].str.contains(f'seed{seed}'), PARAM_NAMES].iloc[0].astype(float)))
        for seed in (47,19,83)
    }
    summary, steps = assess_equifinality(data, variants)
    assert len(summary) == 3 and len(steps) == 120
    assert 'event4' not in summary['场次'].tolist()
    cols = [f'seed{seed}_Q(m³/s)' for seed in (47,19,83)]
    np.testing.assert_allclose(steps['三方案最大差(m³/s)'], np.ptp(steps[cols].to_numpy(), axis=1), atol=1e-12)
