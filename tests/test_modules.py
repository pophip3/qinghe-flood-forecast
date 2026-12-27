"""对独立物理模块进行小样本单元测试，不依赖图表缓存。"""

from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qinghe_xaj import (
    PARAM_NAMES, U_CONV, load_params, evapotranspire, runoff,
    split_sources, route, muskingum, simulate, dc_coefficient, rmse,
)
import xaj_model
from data_validator import load_event


@pytest.fixture(scope="module")
def prm():
    return load_params(ROOT / "params_baseline.csv")


def test_separate_model_modules_are_importable():
    from qinghe_xaj import evaporation, runoff as runoff_func
    from qinghe_xaj import routing, simulation, metrics, parameters
    assert evaporation.evapotranspire is evapotranspire
    assert routing.muskingum is muskingum
    assert simulation.simulate is simulate
    assert metrics.rmse is rmse
    assert parameters.load_params is load_params
    assert callable(runoff_func)


def test_legacy_model_api_is_compatible():
    assert xaj_model.simulate is simulate
    assert xaj_model.runoff is runoff
    assert xaj_model.dc_coefficient is dc_coefficient
    assert xaj_model.U_CONV == pytest.approx(U_CONV)


def test_parameters_are_complete_and_finite(prm):
    assert len(PARAM_NAMES) == 16
    assert set(prm) == set(PARAM_NAMES)
    assert all(np.isfinite(v) for v in prm.values())


def test_missing_parameter_is_rejected(tmp_path):
    df = pd.read_csv(ROOT / "params_initial.csv")
    df = df[df["参数"] != "X"]
    path = tmp_path / "params_incomplete.csv"
    df.to_csv(path, index=False)
    with pytest.raises(ValueError, match="缺少参数"):
        load_params(path)


def test_evaporation_top_layer_simple_case(prm):
    total, wu, wl, wd = evapotranspire(2., 1., 5., 3., 4., prm)
    assert (total, wu, wl, wd) == pytest.approx((1., 6., 3., 4.))


def test_runoff_zero_net_rain(prm):
    assert runoff(0., 30., prm) == pytest.approx((0., 0., 0., 0.))


def test_runoff_is_bounded_for_simple_rain(prm):
    r, rim, frac, overflow = runoff(10., 20., prm)
    assert 0 <= r <= 10
    assert 0 <= rim <= 10
    assert 0 <= frac <= 1
    assert overflow == 0


def test_source_separation_no_available_runoff(prm):
    assert split_sources(0., 0., 8., prm) == pytest.approx((0., 0., 0., 8.))


def test_three_linear_reservoirs_one_step(prm):
    a, b, c = route([1.], [2.], [3.], 5., 6., 7., prm)
    assert a[0] == pytest.approx(prm['CS'] * 5 + (1-prm['CS']) * U_CONV)
    assert b[0] == pytest.approx(prm['CI'] * 6 + (1-prm['CI']) * 2*U_CONV)
    assert c[0] == pytest.approx(prm['CG'] * 7 + (1-prm['CG']) * 3*U_CONV)


def test_muskingum_preserves_constant_flow():
    assert np.allclose(muskingum(np.full(12, 38.), KE=13., x=.16), 38., atol=1e-12)


def test_metrics_identical_series():
    obs = [3., 5., 7., 9.]
    assert dc_coefficient(obs, obs) == pytest.approx(1.)
    assert rmse(obs, obs) == pytest.approx(0.)


def test_simulator_uses_held_parameter_arrays(prm):
    from run_project import load_all, balance
    df, state, _ = load_all()['event1']
    out = simulate(df['面雨量P(mm)'], df['蒸发皿EM(mm)'], prm, state, 'conservative')
    assert len(out['Q']) == len(df) == 40
    assert out['hydrology_mode'] == 'conservative'
    assert np.all(np.isfinite(out['Q']))
    assert balance(df['面雨量P(mm)'], prm, state, out)['水量检验'] == '通过（严格数值容差）'


def test_empty_timestamp_is_rejected(tmp_path):
    frame = pd.read_csv(ROOT / "events/event1.csv")
    frame.loc[2, '时间'] = ''
    path = tmp_path / 'event_with_no_time.csv'
    frame.to_csv(path, index=False)
    with pytest.raises(ValueError, match='时间'):
        load_event(path, strict=True)


def test_bad_timestamp_is_rejected(tmp_path):
    frame = pd.read_csv(ROOT / "events/event1.csv")
    frame.loc[2, '时间'] = '无效时间'
    path = tmp_path / 'event_with_bad_time.csv'
    frame.to_csv(path, index=False)
    with pytest.raises(ValueError, match='时间'):
        load_event(path, strict=True)

@pytest.mark.parametrize(
    'p,ep,wu,wl,wd,expected', [
        (0., 10., 0., 10., 5., (1., 0., 9., 5.)),
        (0., 20., 0., 5., 7., (2., 0., 3., 7.)),
        (0., 30., 0., 1., 4., (3., 0., 0., 2.)),
    ],
)
def test_three_layer_evaporation_branches(p, ep, wu, wl, wd, expected):
    params = {'WUM': 20., 'WLM': 100., 'C': 0.1}
    assert evapotranspire(p, ep, wu, wl, wd, params) == pytest.approx(expected)


def test_missing_rain_gauge_column_is_rejected(tmp_path):
    frame = pd.read_csv(ROOT / 'events/event1.csv').drop(columns='P_青岭(mm)')
    target = tmp_path / 'missing_column.csv'
    frame.to_csv(target, index=False)
    with pytest.raises(ValueError, match='缺少必需'):
        load_event(target)


def test_simulation_rejects_bad_physical_parameter(prm):
    from run_project import load_all
    df, state, _ = load_all()['event1']
    p = df['面雨量P(mm)'].to_numpy(float)
    em = df['蒸发皿EM(mm)'].to_numpy(float)
    for change in ({'X': 0.9}, {'WUM': 0.0}, {'SM': -1.0}, {'IM': 1.5}):
        with pytest.raises(ValueError):
            simulate(p, em, {**prm, **change}, state, 'conservative')


def test_validator_report_can_print_both_outcomes(tmp_path, capsys):
    from data_validator import report
    clean = ROOT / 'events/event1.csv'
    assert report(clean) == []
    frame = pd.read_csv(clean)
    frame.loc[1, '面雨量P(mm)'] = -2
    target = tmp_path / 'bad.csv'
    frame.to_csv(target, index=False)
    assert any('负值' in issue for issue in report(target))
    out = capsys.readouterr().out
    assert '[通过]' in out and '[未通过]' in out
