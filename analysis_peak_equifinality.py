# -*- coding: utf-8 -*-
"""仅用前三场训练洪水复核洪峰敏感性与多解同效性。"""
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np
import pandas as pd

from calibrate import PARAM_BOUNDS
from qinghe_xaj.constants import PARAM_NAMES
from xaj_model import load_params, simulate, dc_coefficient, rmse
from run_project import state_for, WEIGHTS, RAIN_COLS
from data_validator import load_event

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'results'
FIG = OUT / 'formal_figures'
TRAIN_NAMES = ('event1', 'event2', 'event3')


def configure_figure():
    path = Path('/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc')
    if path.exists():
        font_manager.fontManager.addfont(str(path))
        font = font_manager.FontProperties(fname=str(path)).get_name()
        plt.rcParams['font.family'] = font
    plt.rcParams.update({'axes.unicode_minus': False, 'font.size': 9.5,
                         'pdf.fonttype': 42, 'savefig.dpi': 230})


def valid_params(prm):
    """保持与原局部敏感性脚本一致的教学率定约束。"""
    return (prm['WUM'] >= 20 and prm['SM'] >= 25 and
            prm['KE'] * prm['X'] <= 3 and prm['KE'] * (1 - prm['X']) >= 3)


def compute_peak_sensitivity(data, prm, fraction=0.05):
    """固定其余参数；扰动量为参数参考范围宽度的 fraction。"""
    train = []
    for name in TRAIN_NAMES:
        df, state, _ = data[name]
        rain = df['面雨量P(mm)'].to_numpy(float)
        evap = df['蒸发皿EM(mm)'].to_numpy(float)
        obs = df['实测流量Q(m3/s)'].to_numpy(float)
        base_sim = simulate(rain, evap, prm, state, 'conservative')['Q']
        train.append((name, rain, evap, obs, state, base_sim))
    base_dc = np.mean([dc_coefficient(obs, base) for _, _, _, obs, _, base in train])
    base_peak_err = np.mean([abs(base.max()-obs.max())/obs.max()*100
                             for _, _, _, obs, _, base in train])
    rows = []
    for k in PARAM_NAMES:
        lo, hi = PARAM_BOUNDS[k]
        attempts = []
        for direction in (-1, 1):
            target = float(np.clip(prm[k] + direction * fraction * (hi-lo), lo, hi))
            if np.isclose(target, prm[k], atol=1e-12, rtol=0):
                continue
            altered = {**prm, k: target}
            if not valid_params(altered):
                continue
            dcs, peak_flows, peak_errors, timing_deltas = [], [], [], []
            for name, rain, evap, obs, state, base in train:
                sim = simulate(rain, evap, altered, state, 'conservative')['Q']
                dcs.append(dc_coefficient(obs, sim))
                peak_flows.append(abs(sim.max()-base.max())/obs.max()*100)
                peak_errors.append(abs(sim.max()-obs.max())/obs.max()*100)
                timing_deltas.append(abs(np.argmax(sim)-np.argmax(base))*6)
            attempts.append({'参数': k, '方向': '+' if direction>0 else '-',
                             '实际参数值': target, '实际扰动比例(区间%)': 100*abs(target-prm[k])/(hi-lo),
                             '平均DC': float(np.mean(dcs)),
                             '平均峰幅相对变化(百分点)': float(np.mean(peak_flows)),
                             '平均峰幅绝对误差(%)': float(np.mean(peak_errors)),
                             '最大峰时变化(h)': int(max(timing_deltas))})
        if attempts:
            worst = max(attempts, key=lambda r: r['平均峰幅相对变化(百分点)'])
            rows.append({'参数': k, '目标扰动(区间%)': int(100*fraction),
                         '可行方向数': len(attempts),
                         '最显著方向': worst['方向'],
                         '平均峰幅相对变化最大值(百分点)': max(x['平均峰幅相对变化(百分点)'] for x in attempts),
                         '平均峰幅绝对误差最不利增加(百分点)':
                             max(0., max(x['平均峰幅绝对误差(%)'] for x in attempts)-base_peak_err),
                         '平均DC最不利下降': max(0., base_dc-min(x['平均DC'] for x in attempts)),
                         '峰时最大变化(h)': max(x['最大峰时变化(h)'] for x in attempts)})
        else:
            rows.append({'参数': k, '目标扰动(区间%)': int(100*fraction),
                         '可行方向数': 0, '最显著方向': '无可行扰动',
                         '平均峰幅相对变化最大值(百分点)': np.nan,
                         '平均峰幅绝对误差最不利增加(百分点)': np.nan,
                         '平均DC最不利下降': np.nan,
                         '峰时最大变化(h)': np.nan})
    return pd.DataFrame(rows).sort_values('平均峰幅相对变化最大值(百分点)', ascending=False,
                                          na_position='last').reset_index(drop=True)


def assess_equifinality(data, seed_parameters):
    """比较各方案在相同训练洪水和初始状态下的正演结果。"""
    all_rows, per_step = [], []
    name_keys = list(seed_parameters)
    for name in TRAIN_NAMES:
        df, state, _ = data[name]
        p = df['面雨量P(mm)'].to_numpy(float)
        em = df['蒸发皿EM(mm)'].to_numpy(float)
        obs = df['实测流量Q(m3/s)'].to_numpy(float)
        sims = np.column_stack([simulate(p, em, seed_parameters[k], state, 'conservative')['Q']
                                for k in name_keys])
        span = np.ptp(sims, axis=1)
        row = {'场次': name, '方案数': len(name_keys),
               '组间最大逐时段流量差(m³/s)': float(span.max()),
               '组间平均逐时段流量差(m³/s)': float(span.mean()),
               '最大组间洪峰流量差(m³/s)': float(np.ptp(sims.max(axis=0))),
               '三方案DC最低值': float(min(dc_coefficient(obs, sims[:, j]) for j in range(sims.shape[1]))),
               '三方案DC最高值': float(max(dc_coefficient(obs, sims[:, j]) for j in range(sims.shape[1]))),
               '三方案RMSE最低值(m³/s)':float(min(rmse(obs, sims[:, j]) for j in range(sims.shape[1]))),
               '三方案RMSE最高值(m³/s)':float(max(rmse(obs, sims[:, j]) for j in range(sims.shape[1])))}
        all_rows.append(row)
        t = pd.to_datetime(df['时间'])
        for i, dt in enumerate(t):
            per_step.append({'场次': name, '时间': str(dt), '时段': i+1,
                             '观测Q(m³/s)': obs[i],
                             **{f'{key}_Q(m³/s)': sims[i, j] for j,key in enumerate(name_keys)},
                             '三方案最大差(m³/s)': span[i]})
    return pd.DataFrame(all_rows), pd.DataFrame(per_step)


def plot_sensitivity(s5, s2):
    subset = s5.copy().sort_values('平均峰幅相对变化最大值(百分点)', ascending=True)
    fig, axes = plt.subplots(1, 2, figsize=(9.6, 4.55), sharey=True)
    fig.subplots_adjust(left=.12, right=.985, top=.95, bottom=.15, wspace=.18)
    y=np.arange(len(subset)); labels=subset['参数'].tolist()
    a=axes[0]
    a.barh(y, subset['平均峰幅相对变化最大值(百分点)'],height=.66,color='#667e8a')
    a.set_yticks(y,labels);a.set_xlabel('平均洪峰流量变化（%）')
    a.set_title('(a) 洪峰幅值响应',fontsize=10)
    b=axes[1]
    a2=s2.set_index('参数').reindex(labels)
    b.plot(a2['平均峰幅相对变化最大值(百分点)'].values, y, 'o', markersize=4,
           color='#9b775b',label='区间 ±2%')
    b.plot(subset['平均峰幅相对变化最大值(百分点)'].values,y,'s',markersize=4,
           color='#3c6983',label='区间 ±5%')
    b.set_xlabel('平均洪峰流量变化（%）');b.set_title('(b) 扰动尺度比较',fontsize=10)
    b.legend(loc='lower right',frameon=False,fontsize=8)
    for ax in axes:
        ax.grid(axis='x',alpha=.15,lw=.6);ax.set_axisbelow(True)
        ax.spines[['top','right']].set_visible(False)
    for ext in ('png','pdf','svg'):
        fig.savefig(FIG/f'peak_sensitivity_train.{ext}',dpi=255)
    plt.close(fig)


def plot_equifinality(summary, series):
    event = summary.sort_values('组间最大逐时段流量差(m³/s)',ascending=False).iloc[0]['场次']
    selected = series[series['场次']==event]
    t=np.arange(len(selected))*6
    obs=selected['观测Q(m³/s)'].to_numpy()
    colors=['#3b627b','#ae7152','#5a6e59']
    styles=['-','--',':']
    fig,(a,b)=plt.subplots(2,1,figsize=(9.2,4.7),sharex=True,
                           gridspec_kw={'height_ratios':[2.7,1]},layout='constrained')
    a.plot(t,obs,'o-',c='#111111',lw=1.05,ms=2.5,label='教学观测')
    for j,seed in enumerate(('seed47','seed19','seed83')):
        q=selected[f'{seed}_Q(m³/s)'].to_numpy()
        a.plot(t,q,styles[j],lw=1.35,color=colors[j],label=seed)
    a.set_ylabel('流量 Q (m³/s)');a.grid(alpha=.16,lw=.5)
    a.legend(ncol=4,frameon=False,loc='upper right',fontsize=8.1)
    a.set_title(f'(a) {event} 三组冻结 DE 参数的过程线',loc='left',fontsize=10)
    b.plot(t,selected['三方案最大差(m³/s)'],'k-',lw=1.25)
    b.fill_between(t,selected['三方案最大差(m³/s)'],color='#cccccc',alpha=.40)
    b.set_xlabel('自洪水开始的时间 (h)');b.set_ylabel('组间极差\n(m³/s)')
    b.set_title('(b) 同时段三方案模拟值极差',loc='left',fontsize=10)
    b.grid(alpha=.16,lw=.5)
    for ax in (a,b):ax.spines[['top','right']].set_visible(False)
    for ext in ('png','pdf','svg'):
        fig.savefig(FIG/f'equifinality_three_seeds_train.{ext}',dpi=255)
    plt.close(fig)
    return event


def load_training_data():
    # 显式只打开三个训练洪水文件，不读取 event4 的流量序列。
    data = {}
    for name in TRAIN_NAMES:
        df, problems = load_event(ROOT / 'events' / f'{name}.csv', strict=True)
        if problems or len(df) != 40:
            raise ValueError(f'{name} 数据不满足训练要求')
        calculated = df[RAIN_COLS].to_numpy(float) @ WEIGHTS
        delta = float(np.max(np.abs(calculated - df['面雨量P(mm)'].to_numpy(float))))
        if delta > 0.05:
            raise ValueError(f'{name} 面雨量加权计算不匹配')
        data[name] = (df, state_for(name), delta)
    return data


def main():
    OUT.mkdir(exist_ok=True);FIG.mkdir(parents=True,exist_ok=True)
    configure_figure()
    data = load_training_data()
    current = load_params(ROOT/'params_calibrated.csv')
    sens5 = compute_peak_sensitivity(data,current,0.05)
    sens2 = compute_peak_sensitivity(data,current,0.02)
    sens5.to_csv(OUT/'peak_sensitivity_5pct_training.csv',encoding='utf-8-sig',index=False)
    sens2.to_csv(OUT/'peak_sensitivity_2pct_training.csv',encoding='utf-8-sig',index=False)
    plot_sensitivity(sens5,sens2)
    multi = pd.read_csv(ROOT/'params_multistart.csv')
    assert set(multi['方案'].str.extract(r'seed(\d+)')[0].dropna().astype(int)) == {47,19,83}
    params={f'seed{s}': dict(zip(PARAM_NAMES,multi.loc[multi['方案'].str.contains(f'seed{s}'),PARAM_NAMES].iloc[0].astype(float)))
            for s in (47,19,83)}
    summary,series=assess_equifinality(data,params)
    summary.to_csv(OUT/'equifinality_spread_by_training_event.csv',encoding='utf-8-sig',index=False)
    series.to_csv(OUT/'equifinality_three_seeds_training_series.csv',encoding='utf-8-sig',index=False)
    event=plot_equifinality(summary,series)
    print('Peak sensitivity (5%):')
    print(sens5[['参数','可行方向数','平均峰幅相对变化最大值(百分点)','平均DC最不利下降']].head(10).to_string(index=False))
    print('Three-seed comparison:')
    print(summary.to_string(index=False))
    print('Plot event:', event)
    return sens5,summary


if __name__=='__main__':
    main()
