# -*- coding: utf-8 -*-
from pathlib import Path
import sys
import numpy as np
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from xaj_model import load_params, simulate, PARAM_NAMES, muskingum
from calibrate import load_dataset
from run_project import load_all,balance,metrics_for

ROOT=Path(__file__).resolve().parents[1]


def test_four_events_quality_and_thiessen_weights():
    df=load_all()
    assert set(df)=={f'event{x}' for x in range(1,5)}
    assert all(len(v[0])==40 and v[2]<=0.05 for v in df.values())


def test_train_holdout_blocked():
    with pytest.raises(ValueError, match='event4'):
        load_dataset(('event1','event4'))


def test_params_satisfy_bands():
    p=load_params(ROOT/'params_calibrated.csv')
    assert set(p)==set(PARAM_NAMES)
    assert 20<=p['WUM']<=25 and 25<=p['SM']<=40
    assert 0<=p['X']<=0.4
    assert p['KE']*p['X'] <=3 and p['KE']*(1-p['X'])>=3


def test_muskingum_constant_input():
    result=muskingum(np.repeat(12.,20),ke_test:=12.,x=.15)
    assert np.allclose(result,12.0,atol=1e-8)


def test_all_four_dc_pass_and_balance():
    prm=load_params(ROOT/'params_calibrated.csv')
    for name,(df,state,_) in load_all().items():
        p=df['面雨量P(mm)'].to_numpy(float)
        sim=simulate(p,df['蒸发皿EM(mm)'].to_numpy(float),prm,state,hydrology_mode='conservative')
        assert metrics_for(df,sim)['DC']>=0.85
        assert balance(p,prm,state,sim)['水量检验']=='通过（严格数值容差）'
