# -*- coding: utf-8 -*-
"""一键校验、正演、精度评估、水量核算、过程线与敏感性分析。"""
from pathlib import Path
import re
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager
from xaj_model import load_params, simulate, PARAM_NAMES, dc_coefficient, rmse, U_CONV, DT_H
from data_validator import load_event
from calibrate import IDX, PARAM_BOUNDS, PARAM_TABLE

ROOT=Path(__file__).resolve().parent
OUT=ROOT/'results'
font_path='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'
if Path(font_path).exists():
    font_manager.fontManager.addfont(font_path)
    plt.rcParams['font.sans-serif']=['Noto Sans CJK JP','DejaVu Sans']
plt.rcParams['axes.unicode_minus']=False
RAIN_COLS=[f'P_{name}(mm)' for name in ('青岭','石林','溪口','龙潭','白沙','梅溪')]
def load_thiessen_weights():
    """从流域资料读取权重，杜绝在代码里另外写一份难以更新的常数。"""
    basin=pd.read_csv(ROOT/'basin_info.csv').set_index('项目')
    raw=str(basin.loc['泰森权重','取值'])
    names=('青岭','石林','溪口','龙潭','白沙','梅溪')
    nums=[]
    for name in names:
        m=re.search(re.escape(name)+r'\s*([01](?:\.\d+)?)',raw)
        if m is None:
            raise ValueError(f'找不到站点 {name} 的泰森权重')
        nums.append(float(m.group(1)))
    values=np.asarray(nums,float)
    if np.any(values<0) or not np.isclose(np.sum(values),1.0,atol=1e-10):
        raise ValueError('泰森权重必须非负且总和为 1')
    return values

WEIGHTS=load_thiessen_weights()


def state_for(name):
    s=IDX.loc[name]
    state={k:float(s[f'初始{k}(mm)']) for k in ('WU','WL','WD','S')}
    state.update({k:float(s[f'初始{k}(m³/s)']) for k in ('QS','QI','QG')})
    return state


def balance(p, prm, state, out):
    """水量审计：土壤-自由水-产流三级守恒；另公开原版面积重复计入误差。"""
    p=np.asarray(p,float)
    rim=np.asarray(out['RIM'],float)
    r_perm=out['R']-rim
    W0=sum(min(state[k],prm[k+'M']) for k in ('WU','WL','WD'))
    S0=min(state['S'],prm['SM'])
    dW=out['W']-np.r_[W0,out['W'][:-1]]
    dS=out['S']-np.r_[S0,out['S'][:-1]]
    src=out['RS_mm']+out['RI_mm']+out['RG_mm']
    pe=p-out['E']
    soil_in=pe-rim if out['hydrology_mode']=='conservative' else pe
    soil=soil_in-r_perm-dW
    free=r_perm-dS-(src-rim)
    physical=pe-dW-dS-src
    max_layer=float(max(np.max(np.abs(soil)),np.max(np.abs(free))))
    max_physical=float(np.max(np.abs(physical)))
    # 逐个核算三水源离散线性水库的入流 - 出流 - 蓄水变化。
    route_residuals=[]
    for incoming, key, ckey in ((out['RS_mm'],'QS','CS'),
                                (out['RI_mm'],'QI','CI'),
                                (out['RG_mm'],'QG','CG')):
        c=prm[ckey]
        current=out[key]/U_CONV
        prev=np.r_[state[key]/U_CONV,current[:-1]]
        route_residuals.append(np.max(np.abs(incoming-current-c/(1-c)*(current-prev))))
    route_max=float(max(route_residuals))
    # 马斯京根离散连续性：dV=dt/2*(I_t+I_(t-1)-O_t-O_(t-1))。
    inflow=out['Q_in'];flow=out['Q']
    storage=prm['KE']/(DT_H*U_CONV)*(prm['X']*inflow+(1-prm['X'])*flow)
    channel_max=float(np.max(np.abs(np.diff(storage)-
        (inflow[1:]+inflow[:-1]-flow[1:]-flow[:-1])/(2*U_CONV)))) if len(flow)>1 else 0.0

    total=float(np.sum(physical))
    # 独立逐时段/整体严格审计，保留 1e-7 mm 仅用于数值舍入
    strict=bool(max_layer<1e-7 and max_physical<1e-7 and abs(total)<1e-7
                and route_max<1e-7 and channel_max<1e-7)
    return {'土壤层最大时段残差(mm)':float(np.max(np.abs(soil))),
            '自由水最大时段残差(mm)':float(np.max(np.abs(free))),
            '全链路最大时段残差(mm)':max_physical,
            '三水源汇流最大残差(mm)':route_max,
            '马斯京根连续性最大残差(mm)':channel_max,
            '全链路闭合残差累计(mm)':total,
            '全链路闭合残差占降水(%)':abs(total)/max(float(np.sum(p)),1e-12)*100,
            '不透水产流累计(mm)':float(np.sum(rim)),
            '水量检验':'通过（严格数值容差）' if strict else '不满足严格守恒'}


def load_all():
    data={}
    for i in range(1,5):
        name=f'event{i}'
        df,issues=load_event(ROOT/'events'/f'{name}.csv',strict=True)
        p=df['面雨量P(mm)'].to_numpy(float)
        p_from_stations=df[RAIN_COLS].to_numpy(float)@WEIGHTS
        maxerr=max(abs(p-p_from_stations))
        if maxerr>0.05:
            raise ValueError(f'{name} 面雨量和六站泰森加权结果差异 {maxerr:.3f} mm，超过0.05 mm')
        data[name]=(df,state_for(name),maxerr)
    return data


def metrics_for(df,out):
    obs=df['实测流量Q(m3/s)'].to_numpy(float)
    sim=out['Q']; peak_obs_idx=int(np.argmax(obs));peak_sim_idx=int(np.argmax(sim))
    return {'DC':float(dc_coefficient(obs,sim)),
            'RMSE(m³/s)':float(rmse(obs,sim)),
            'MAE(m³/s)':float(np.mean(np.abs(obs-sim))),
            '平均偏差(m³/s)':float(np.mean(sim-obs)),
            '过程水量相对误差(%)':float(100*(np.sum(sim)-np.sum(obs))/np.sum(obs)),
            '实测洪峰(m³/s)':float(max(obs)),
            '模拟洪峰(m³/s)':float(max(sim)),
            '洪峰相对误差(%)':float(100*(max(sim)-max(obs))/max(obs)),
            '洪峰时间偏差(h)':int(6*(peak_sim_idx-peak_obs_idx))}


def draw_curve(name,df,initial,pred):
    t=pd.to_datetime(df['时间'])
    fig,ax=plt.subplots(figsize=(11,5.45),dpi=155)
    ax.plot(t,df['实测流量Q(m3/s)'],label='实测流量',color='#132d42',linewidth=2.0)
    ax.plot(t,initial,label='初始参数模拟',color='#c79542',linewidth=1.65,linestyle='--')
    ax.plot(t,pred,label='率定参数模拟',color='#26877a',linewidth=1.8)
    ax.set_title(f'{name}  洪水过程线对比',fontweight='bold',fontsize=13)
    ax.set_xlabel('时间');ax.set_ylabel('流量 (m³/s)')
    ax.grid(alpha=0.2)
    ax.legend(loc='upper right',ncol=3,fontsize=9,frameon=False)
    fig.autofmt_xdate(rotation=20)
    fig.tight_layout()
    fig.savefig(OUT/f'{name}_hydrograph.png',bbox_inches='tight')
    plt.close(fig)


def sensitivity(data,prm,hydrology_mode='conservative'):
    base=[]
    for name in ('event1','event2','event3'):
        df,st,_=data[name]
        base.append((df['面雨量P(mm)'].to_numpy(float),df['蒸发皿EM(mm)'].to_numpy(float),df['实测流量Q(m3/s)'].to_numpy(float),st))
    rows=[]
    for k in PARAM_NAMES:
        low,high=PARAM_BOUNDS[k]; delta=0.05*(high-low)
        trials=[]
        for sign in (-1,1):
            val=float(np.clip(prm[k]+sign*delta,low,high))
            if val==prm[k]:continue
            altered={**prm,k:val}
            if altered['WUM']<20 or altered['SM']<25 or altered['KE']*altered['X']>3 or altered['KE']*(1-altered['X'])<3:
                continue
            score=[]
            for p,em,q,st in base:
                sim=simulate(p,em,altered,st,hydrology_mode=hydrology_mode)['Q']
                score.append(dc_coefficient(q,sim))
            trials.append(np.mean(score))
        base_dc=np.mean([dc_coefficient(q,simulate(p,em,prm,st,hydrology_mode=hydrology_mode)['Q']) for p,em,q,st in base])
        drop=max(0,base_dc-min(trials)) if trials else 0
        rows.append({'参数':k,'扰动幅度(参考范围的%)':5,'平均DC最不利变化':drop})
    result=pd.DataFrame(rows).sort_values('平均DC最不利变化',ascending=False).reset_index(drop=True)
    result.to_csv(OUT/'sensitivity.csv',index=False,encoding='utf-8-sig')
    fig,ax=plt.subplots(figsize=(8.5,4.5),dpi=160)
    top=result.head(9).iloc[::-1]
    ax.barh(top['参数'],top['平均DC最不利变化'],color='#317d71')
    ax.set_xlabel('平均 DC 最大降低量（单参数在参考范围内扰动 5%）')
    ax.set_title('参数局部敏感性分析（仅率定场）',fontweight='bold')
    ax.grid(axis='x',alpha=0.15)
    fig.tight_layout();fig.savefig(OUT/'sensitivity.png',bbox_inches='tight');plt.close(fig)
    return result


def make_extra_audits(data, prm, mdf):
    """冻结参数后诊断；原模式差异比较使用 IM>0 的基线参数防止零不透水率掩蔽差异。"""
    compare=[]
    physical_ref = load_params(ROOT/'params_baseline.csv')
    if physical_ref['IM'] <= 0.0:
        raise ValueError('水量差异实验要求正的不透水率，不能用 IM=0 混淆守恒对比')
    for name,(df,st,_) in data.items():
        p=df['面雨量P(mm)'].to_numpy(float)
        em=df['蒸发皿EM(mm)'].to_numpy(float)
        obs=df['实测流量Q(m3/s)'].to_numpy(float)
        tc=simulate(p,em,physical_ref,st,hydrology_mode='teaching')
        co=simulate(p,em,physical_ref,st,hydrology_mode='conservative')
        compare.append({'场次':name,'对照参数':'冻结基线参数','对照IM':physical_ref['IM'],
                        '原教学版DC(相同参数)':dc_coefficient(obs,tc['Q']),
                        '守恒版DC(相同参数)':dc_coefficient(obs,co['Q']),
                        '原教学版真实闭合残差(mm)':balance(p,physical_ref,st,tc)['全链路闭合残差累计(mm)'],
                        '守恒版真实闭合残差(mm)':balance(p,physical_ref,st,co)['全链路闭合残差累计(mm)']})
    pd.DataFrame(compare).to_csv(OUT/'teaching_vs_conservative.csv',index=False,encoding='utf-8-sig')
    # 仅 ±1% 的局部参数扰动用于稳健性诊断；基础率定不依据 event4 指标调整。
    # 单参数敏感性图同样仅使用三场训练数据（避免测试集参与模型设计）。
    df,st,_=data['event4']
    p=df['面雨量P(mm)'].to_numpy(float);em=df['蒸发皿EM(mm)'].to_numpy(float)
    obs=df['实测流量Q(m3/s)'].to_numpy(float)
    tests=[]
    for k in PARAM_NAMES:
        low,high=PARAM_BOUNDS[k]
        for sign in (-1,1):
            val=float(np.clip(prm[k]*(1+0.01*sign),low,high))
            # 符合物理约束才计算；检验仅用于结论稳健性审计，不改率定参数
            alternate={**prm,k:val}
            if alternate['WUM']<20 or alternate['SM']<25 or alternate['KE']*alternate['X']>3 or alternate['KE']*(1-alternate['X'])<3:
                continue
            o=simulate(p,em,alternate,st,hydrology_mode='conservative')
            tests.append({'参数':k,'变动(%)':sign*1,'原值':prm[k], '变化后':val,'独立检验DC':float(dc_coefficient(obs,o['Q']))})
    pd.DataFrame(tests).to_csv(OUT/'holdout_perturbation_audit.csv',index=False,encoding='utf-8-sig')


def main():
    OUT.mkdir(exist_ok=True)
    data=load_all()
    prm=load_params(ROOT/'params_calibrated.csv')
    prm0=load_params(ROOT/'params_initial.csv')
    metric_rows=[];bal_rows=[]
    for i,(name,(df,st,precip_diff)) in enumerate(data.items(),1):
        p=df['面雨量P(mm)'].to_numpy(float)
        em=df['蒸发皿EM(mm)'].to_numpy(float)
        ini=simulate(p,em,prm0,st,hydrology_mode='conservative')['Q']
        out=simulate(p,em,prm,st,hydrology_mode='conservative')
        met=metrics_for(df,out)
        met0=metrics_for(df,{'Q':ini})
        metric_rows.append({'场次':name,'用途':'率定' if i<=3 else '独立检验',
                            '初始DC':met0['DC'],'率定后DC':met['DC'],
                            **{k:v for k,v in met.items() if k!='DC'},
                            '雨量权重最大误差(mm)':precip_diff,
                            '数据校验':'通过'})
        bal_rows.append({'场次':name,**balance(p,prm,st,out)})
        pd.DataFrame({'时间':df['时间'],'面雨量(mm)':p,'实测Q(m³/s)':df['实测流量Q(m3/s)'],
                      '初值模拟Q(m³/s)':ini,'率定模拟Q(m³/s)':out['Q'],
                      '入库流量Q(m³/s)':out['Q_in'],
                      '模拟蒸散发(mm)':out['E'],'模拟产流(mm)':out['R'],
                      '不透水产流(mm)':out['RIM'],'地表径流(mm)':out['RS_mm'],
                      '壤中径流(mm)':out['RI_mm'],'地下径流(mm)':out['RG_mm'],
                      '土壤蓄水W(mm)':out['W'],'自由水S(mm)':out['S']}).to_csv(
                         OUT/f'{name}_prediction.csv',index=False,encoding='utf-8-sig')
        draw_curve(name,df,ini,out['Q'])
    mdf=pd.DataFrame(metric_rows);bdf=pd.DataFrame(bal_rows)
    mdf.to_csv(OUT/'metrics.csv',index=False,encoding='utf-8-sig')
    bdf.to_csv(OUT/'water_balance.csv',index=False,encoding='utf-8-sig')
    sensitivity(data,prm)
    make_extra_audits(data,prm,mdf)
    print('\n======= 率定/独立检验结果 =======')
    print(mdf[['场次','用途','初始DC','率定后DC','RMSE(m³/s)','洪峰相对误差(%)']].to_string(index=False,float_format=lambda x:f'{x:.4f}'))
    print('\n======= 水量平衡 =======')
    print(bdf[['场次','土壤层最大时段残差(mm)','自由水最大时段残差(mm)','全链路闭合残差占降水(%)','水量检验']].to_string(index=False,float_format=lambda x:f'{x:.4f}'))
    assert all(mdf['率定后DC']>=0.85),'未达到DC≥0.85'
    assert all(bdf['水量检验']=='通过（严格数值容差）'),'有水量核算未通过'
    print('\n[通过] 四场DC≥0.85；数据、泰森权重、严格逐时段水量平衡全部通过。')

if __name__=='__main__':main()
