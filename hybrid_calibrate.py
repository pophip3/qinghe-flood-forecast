# -*- coding: utf-8 -*-
"""双阶段有约束率定（DE 全局多起点 + TRF 峰区加权精修）。
训练函数仅允许 event1—event3；独立检验 event4 仅在模型冻结后由 run_project.py 读取。
三场一视同仁。算法与选择规则在检验前固定，不使用检验指标挑选种子、权重或参数。
"""
from __future__ import annotations
import argparse
from pathlib import Path
import json
import numpy as np
import pandas as pd
from scipy.optimize import least_squares
from calibrate import ROOT, PARAM_BOUNDS, calibrate, load_dataset
from xaj_model import PARAM_NAMES, simulate, dc_coefficient, rmse, load_params

NAMES = tuple(PARAM_NAMES)
TRAIN_NAMES = ('event1', 'event2', 'event3')
SEEDS = (19, 47, 83)
PEAK_WINDOW = 2.0  # 2 x 6h standard deviations
PEAK_EXTRA_WEIGHT = 1.5
REGULARIZATION = 0.0005


def load_training():
    # fail closed: the calibrate loader rejects event4 explicitly
    training = load_dataset(TRAIN_NAMES)
    assert len(training) == 3
    return training


def constrained_bounds():
    bounds = [PARAM_BOUNDS[name] for name in NAMES]
    # WUM, SM cannot be lower than the largest initial storage across three training events
    idx = pd.read_csv(ROOT/'events_index.csv').set_index('场次编号')
    maxima = {'WUM': max(float(idx.loc[n, '初始WU(mm)']) for n in TRAIN_NAMES),
              'SM': max(float(idx.loc[n, '初始S(mm)']) for n in TRAIN_NAMES)}
    for name, val in maxima.items():
        j=NAMES.index(name)
        bounds[j]=(max(bounds[j][0], val), bounds[j][1])
    low, high=np.array(bounds,float).T
    return low,high


def score_training(params, training):
    metrics=[]
    for p,em,q,st in training:
        pred=simulate(p,em,params,st,hydrology_mode='conservative')['Q']
        metrics.append({'DC':dc_coefficient(q,pred), 'RMSE':rmse(q,pred),
                        '峰幅误差%':float(100*(np.max(pred)-np.max(q))/np.max(q)),
                        '峰时偏差h':int(6*(np.argmax(pred)-np.argmax(q))),
                        '过程水量偏差%':float(100*(np.sum(pred)-np.sum(q))/np.sum(q))})
    return metrics


def residual_for_training(vec, training, original, low, high):
    theta=dict(zip(NAMES,np.asarray(vec,float)))
    parts=[]
    for p,em,q,st in training:
        pred=simulate(p,em,theta,st,'conservative')['Q']
        sigma=max(float(np.std(q)),1.0)
        i=np.arange(len(q),dtype=float)
        center=int(np.argmax(q))
        weights=1+PEAK_EXTRA_WEIGHT*np.exp(-0.5*((i-center)/PEAK_WINDOW)**2)
        # Event-normalized residual; each event has the same total unit weight.
        parts.append((pred-q)/sigma*np.sqrt(weights/len(q)/len(training)))
        # A small integrated volume term discourages systematic event bias.
        parts.append(np.array([0.025*(np.sum(pred)-np.sum(q))/max(np.sum(q),1.)]))
    parts.append(np.sqrt(REGULARIZATION/len(NAMES))*(vec-original)/(high-low))
    # Nonnegative Muskingum coefficients and constrained KI+KG penalty
    parts.append(np.array([
        max(0.0,theta['KE']*theta['X']-3.0)*0.12,
        max(0.0,3.0-theta['KE']*(1-theta['X']))*0.12,
        max(0.0,theta['KI']+theta['KG']-0.7)*0.12,
    ]))
    return np.concatenate(parts)


def fit(start, training, original, low, high, nfev=180):
    x0=np.clip(np.array([start[k] for k in NAMES]),low+1e-9,high-1e-9)
    res=least_squares(residual_for_training,x0,args=(training,original,low,high),
                      bounds=(low,high),method='trf',loss='linear',
                      max_nfev=nfev,xtol=1e-9,ftol=1e-9,gtol=1e-9,x_scale='jac')
    prm=dict(zip(NAMES,map(float,res.x)))
    return prm,res


def weighted_training_loss(prm,training,original,low,high):
    x=np.array([prm[k] for k in NAMES]);r=residual_for_training(x,training,original,low,high)
    return float(np.dot(r,r))


def main(retrain=True):
    training=load_training()
    ref=load_params(ROOT/'params_initial.csv')
    original=np.array([ref[k] for k in NAMES])
    low,high=constrained_bounds()
    initial=load_params(ROOT/'params_baseline.csv')
    choices=[('DE_历史基线_seed47',initial)]
    if retrain:
        for seed in (19,83):
            prm,res=calibrate(maxiter=55,popsize=6,seed=seed,hydrology_mode='conservative')
            choices.append((f'DE_seed{seed}_55x6',prm))
            print(f'DE seed={seed}, loss={res.fun:.7g}, nfev={res.nfev}',flush=True)
    else:
        multi=pd.read_csv(ROOT/'params_multistart.csv')
        for _, row in multi.iloc[1:].iterrows():
            choices.append((row['方案'], {k:float(row[k]) for k in NAMES}))
    # Five initial guesses: three training-only DE starts + two seeded local jitters.
    # The perturbations use no information from event4.
    for jitter_seed in (101, 137):
        rng=np.random.default_rng(jitter_seed)
        x=np.array([initial[k] for k in NAMES]) + (high-low)*rng.normal(0, 0.012, size=len(NAMES))
        x=np.clip(x,low+1e-9,high-1e-9)
        choices.append((f'训练起点扰动_seed{jitter_seed}',dict(zip(NAMES,x))))
    rows=[]
    candidates=[]
    for name,start in choices:
        init_loss=weighted_training_loss(start,training,original,low,high)
        new,res=fit(start,training,original,low,high)
        final_loss=weighted_training_loss(new,training,original,low,high)
        scores=score_training(new,training)
        dcs=[z['DC'] for z in scores]
        record={'候选名':name,'精修前训练目标':init_loss,'精修后训练目标':final_loss,
                '训练平均DC':float(np.mean(dcs)),'训练最小DC':float(min(dcs)),
                '平均峰幅绝对误差(%)':float(np.mean([abs(z['峰幅误差%']) for z in scores])),
                '平均洪峰时差绝对值(h)':float(np.mean([abs(z['峰时偏差h']) for z in scores])),
                '局部精修次数':int(res.nfev), '局部优化状态':int(res.status),**new}
        rows.append(record)
        candidates.append((final_loss,name,new))
        print('TRF',name, 'init/final',f'{init_loss:.7g}/{final_loss:.7g}',
              'DC',f'{np.mean(dcs):.6f}', 'nfev',res.nfev,flush=True)
    # Single, predeclared TRAIN-ONLY criterion. NEVER evaluate event4 here.
    candidates.sort(key=lambda r:(r[0],r[1]))
    selected=candidates[0]
    out=ROOT/'results';out.mkdir(exist_ok=True)
    pd.DataFrame(rows).to_csv(out/'hybrid_candidate_comparison_training_only.csv',index=False,encoding='utf-8-sig')
    prm=selected[2]
    template=pd.read_csv(ROOT/'params_initial.csv')
    template['参数值']=[f'{prm[k]:.12f}' for k in template['参数']]
    template.to_csv(ROOT/'params_calibrated.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame([{'种子名':selected[1],'训练加权目标':selected[0],
                  '模型模式':'conservative',
                  '精修方法':'TRF least_squares',
                  '选择数据':'event1,event2,event3',
                  '峰区权重':PEAK_EXTRA_WEIGHT,
                  '峰区宽度(时段)':PEAK_WINDOW,
                  '正则系数':REGULARIZATION}]).to_csv(out/'hybrid_method_config.csv',index=False,encoding='utf-8-sig')
    print('TRAIN-ONLY SELECTION:',selected[1],f'{selected[0]:.7g}',flush=True)
    return prm

if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('--reuse-global-seeds',action='store_true',help='直接使用历史DE候选作为初值，仍重新运行局部精修')
    args=a.parse_args()
    main(not args.reuse_global_seeds)
