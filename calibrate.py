# -*- coding: utf-8 -*-
"""青河新安江模型率定：event1~3 训练；event4 永不进入目标函数。"""
from pathlib import Path
import argparse
import numpy as np
import pandas as pd
from scipy.optimize import differential_evolution
from xaj_model import PARAM_NAMES, load_params, simulate, dc_coefficient
from data_validator import load_event

ROOT = Path(__file__).resolve().parent
IDX = pd.read_csv(ROOT / 'events_index.csv').set_index('场次编号')
PARAM_TABLE = pd.read_csv(ROOT / 'params_initial.csv')
PARAM_BOUNDS = {str(r['参数']): tuple(map(float, str(r['参考范围']).split('~'))) for _,r in PARAM_TABLE.iterrows()}


def load_dataset(names=('event1','event2','event3')):
    names=tuple(names)
    authorized={'event1','event2','event3'}
    if not names or len(set(names)) != len(names) or set(names) - authorized:
        raise ValueError('率定仅允许不重复的 event1、event2、event3；event4 禁止参与率定')
    out=[]
    for name in names:
        df, issues = load_event(ROOT/'events'/f'{name}.csv', strict=True)
        if issues or len(df) != 40:
            raise ValueError(f'{name} 数据长度或质量校验未通过')
        idx = IDX.loc[name]
        st = {k: float(idx[f'初始{k}(mm)']) for k in ('WU','WL','WD','S')}
        st.update({k: float(idx[f'初始{k}(m³/s)']) for k in ('QS','QI','QG')})
        out.append((df['面雨量P(mm)'].to_numpy(float),
                    df['蒸发皿EM(mm)'].to_numpy(float),
                    df['实测流量Q(m3/s)'].to_numpy(float),st))
    return out


def calibrate(maxiter=100, popsize=8, seed=47, hydrology_mode="conservative"):
    training = load_dataset()
    params0 = load_params(ROOT/'params_initial.csv')
    bounds=[PARAM_BOUNDS[k] for k in PARAM_NAMES]
    # 避免在优化时把数据包给定的初始土层及自由水存储量截断
    max_wu=max(float(IDX.loc[n,'初始WU(mm)']) for n in ('event1','event2','event3'))
    max_s=max(float(IDX.loc[n,'初始S(mm)']) for n in ('event1','event2','event3'))
    bounds[PARAM_NAMES.index('WUM')] = (max(max_wu,bounds[PARAM_NAMES.index('WUM')][0]),bounds[PARAM_NAMES.index('WUM')][1])
    bounds[PARAM_NAMES.index('SM')] = (max(max_s,bounds[PARAM_NAMES.index('SM')][0]),bounds[PARAM_NAMES.index('SM')][1])
    x0=np.array([params0[k] for k in PARAM_NAMES]); spans=np.array([b-a for a,b in bounds])

    def objective(x):
        prm=dict(zip(PARAM_NAMES,x))
        ke, xx=prm['KE'],prm['X']
        # 马斯京根法系数非负约束：0 <= 2 KE X <= dt <= 2 KE(1-X)
        penalty=2*(max(0,ke*xx-3)**2+max(0,3-ke*(1-xx))**2)
        if prm['KI']+prm['KG']>0.7:
            penalty+=10*(prm['KI']+prm['KG']-0.7)**2
        errors=[]
        for p,em,q,st in training:
            try:
                est=simulate(p,em,prm,st,hydrology_mode=hydrology_mode)['Q']
            except (ZeroDivisionError,ValueError,OverflowError):
                return 1e10
            if not np.isfinite(est).all():
                return 1e10
            errors.append(1-dc_coefficient(q,est))
        # 轻微正则减弱高维参数漂移
        return float(np.mean(errors)+penalty+0.002*np.mean(((x-x0)/spans)**2))

    res=differential_evolution(objective,bounds,seed=seed,maxiter=maxiter,popsize=popsize,
                               tol=0.001,atol=0,polish=True,workers=1)
    prm=dict(zip(PARAM_NAMES,res.x))
    return prm,res


def save_calibrated(prm, path=ROOT/'params_calibrated.csv'):
    table=PARAM_TABLE.copy()
    table['参数值']=[f'{prm[k]:.9f}' for k in table['参数']]
    table.to_csv(path,index=False,encoding='utf-8-sig')


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--maxiter',type=int,default=100)
    ap.add_argument('--popsize',type=int,default=8)
    ap.add_argument('--seed',type=int,default=47)
    ap.add_argument('--mode',choices=['teaching','conservative'],default='conservative')
    a=ap.parse_args()
    prm,res=calibrate(a.maxiter,a.popsize,a.seed,a.mode)
    save_calibrated(prm)
    print('优化停止原因:',res.message,'目标函数:',res.fun)
    print(f'参数文件: params_calibrated.csv（仅由 event1~event3 率定，模式 {a.mode}）')
