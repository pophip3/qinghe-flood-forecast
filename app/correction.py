"""O1: sequential outlet-state assimilation, separate from issued forecasts."""
import json
import math
from pathlib import Path

import numpy as np
from .model_client import simulate
from qinghe_xaj.constants import DT_H
from qinghe_xaj.metrics import rmse
from .extensions import ensemble_input
from .service import compact, digest
from .store import log, utc_now

OBS_COLUMN = '实测流量Q(m3/s)'
MAX_OBSERVATION = 1e7


def initialize_corrections(conn):
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS corrections (
      id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES forecast_runs(id),
      parent_id INTEGER REFERENCES corrections(id),
      operator TEXT NOT NULL, created_at TEXT NOT NULL,
      spec_json TEXT NOT NULL, spec_sha256 TEXT NOT NULL,
      result_json TEXT NOT NULL, result_sha256 TEXT NOT NULL,
      implementation_sha256 TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_corrections_run ON corrections(run_id,id);
    ''')


def implementation_identity():
    return digest(Path(__file__).read_bytes())


def rolling_route(inflow, baseline, observations, gain, ke, x, dt=DT_H):
    """Predict first, assimilate the available observation second; keep the next prior causal."""
    inflow = np.asarray(inflow, float)
    baseline = np.asarray(baseline, float)
    observations = np.asarray(observations, float)
    if (inflow.ndim != 1 or baseline.shape != inflow.shape or not len(inflow)
            or observations.ndim != 1 or len(observations) > len(inflow)
            or not np.isfinite(inflow).all() or not np.isfinite(baseline).all()
            or np.any(inflow < 0) or np.any(baseline < 0)
            or not np.isfinite(observations).all()
            or np.any((observations < 0) | (observations > MAX_OBSERVATION))
            or not math.isfinite(gain) or not 0 <= gain <= 1):
        raise ValueError('观测值、增益或输入序列不合法')
    den = ke * (1 - x) + dt / 2
    if den <= 0:
        raise ValueError('河道参数无效')
    c0, c1, c2 = (dt / 2 - ke*x)/den, (dt / 2 + ke*x)/den, (ke*(1-x)-dt/2)/den
    if min(c0,c1,c2) < -1e-12:
        raise ValueError('河道演算系数不满足非负条件')
    n, k = len(inflow), len(observations)
    prior, analysis = np.empty(n), np.empty(n)
    increments = np.zeros(n)
    for t in range(n):
        prior[t] = baseline[0] if t == 0 else c0*inflow[t] + c1*inflow[t-1] + c2*analysis[t-1]
        analysis[t] = prior[t]
        if t < k:
            analysis[t] += gain * (observations[t] - prior[t])
            # External state update changes river storage; it is not physical rainfall runoff.
            increments[t] = ke*3600*(1-x)*(analysis[t]-prior[t])
    if not np.isfinite(analysis).all() or np.any(analysis < -1e-10):
        raise ValueError('校正后流量异常')
    return prior, analysis, increments


def source(conn, run_id):
    row, df, params, state = ensemble_input(conn, run_id)
    result = simulate(df['面雨量P(mm)'].to_numpy(float), df['蒸发皿EM(mm)'].to_numpy(float),
                      params, state, hydrology_mode='conservative')
    if digest(compact(result['Q'].tolist())) != row['output_sha256']:
        raise ValueError('原预报输出摘要不匹配')
    return df, params, result


def compute(conn, run_id, spec):
    df, params, model = source(conn, run_id)
    gain, observations, origins = spec['gain'], spec['observations'], spec['origins']
    if len(observations) != len(origins) or any(x not in ('archive','submitted') for x in origins):
        raise ValueError('观测来源记录不合法')
    for t, value in enumerate(observations):
        if t >= len(df) or (origins[t] == 'archive' and float(df[OBS_COLUMN].iloc[t]) != value):
            raise ValueError('历史观测与原快照不一致')
    prior, analysis, increments = rolling_route(model['Q_in'], model['Q'], observations, gain, params['KE'], params['X'])
    k, n = len(observations), len(df)
    return {'method':'muskingum_outlet_state_update','gain':gain,'observed_steps':k,'total_steps':n,
            'time':df['时间'].astype(str).tolist(), 'cutoff_time':str(df['时间'].iloc[k-1]) if k else None,
            'baseline':model['Q'].tolist(), 'observed':list(observations)+[None]*(n-k),
            'prior':prior[:k].tolist()+[None]*(n-k),
            'analysis':analysis[:k].tolist()+[None]*(n-k),
            'forecast': [None]*k+analysis[k:].tolist(),
            'storage_increment_m3':increments[:k].tolist(),
            'net_storage_increment_m3':float(increments.sum()),
            'absolute_storage_increment_m3':float(np.abs(increments).sum()),
            'baseline_prefix_rmse':rmse(observations,model['Q'][:k]) if k else None,
            'one_step_prefix_rmse':rmse(observations,prior[:k]) if k else None,
            'next_forecast':float(analysis[k]) if k<n else None,
            'interpretation':'历史流量按到达顺序同化；未来降雨采用已冻结的教学情景。校正只改变河道出口状态，增量单独计账，不替代原预报及其水量检验。'}


def get_correction(conn, correction_id):
    row = conn.execute('SELECT * FROM corrections WHERE id=?',(correction_id,)).fetchone()
    if not row:
        raise ValueError('实时校正记录不存在')
    record = dict(row)
    record['spec'] = json.loads(record.pop('spec_json'))
    record['result'] = json.loads(record.pop('result_json'))
    return record


def save(conn,run_id,parent_id,spec,operator):
    result = compute(conn,run_id,spec)
    a,b = compact(spec),compact(result)
    cur=conn.execute('''INSERT INTO corrections(run_id,parent_id,operator,created_at,spec_json,spec_sha256,
                        result_json,result_sha256,implementation_sha256) VALUES(?,?,?,?,?,?,?,?,?)''',
                     (run_id,parent_id,operator,utc_now(),a,digest(a),b,digest(b),implementation_identity()))
    log(conn,operator,'correction_advance' if parent_id else 'correction_create','correction',cur.lastrowid,
        {'run_id':run_id,'parent_id':parent_id,'observed_steps':len(spec['observations']),'gain':spec['gain']})
    return get_correction(conn,cur.lastrowid)


def create(conn,run_id,observed_steps,gain,operator):
    df,_,_ = source(conn,run_id)
    if not 0 <= observed_steps <= len(df):
        raise ValueError('已到达观测时段数超出范围')
    spec={'gain':gain,'observations':df[OBS_COLUMN].iloc[:observed_steps].astype(float).tolist(),
          'origins':['archive']*observed_steps}
    return save(conn,run_id,None,spec,operator)


def verified(record):
    return (record['implementation_sha256'] in (implementation_identity(), '28c7e1a2503c12bb4c2825e92d14ab641610883de5e1aa8a6215afbd12a07ecb')
            and digest(compact(record['spec']))==record['spec_sha256']
            and digest(compact(record['result']))==record['result_sha256'])


def advance(conn,correction_id,seq,observed,operator):
    old = get_correction(conn,correction_id)
    if not verified(old) or digest(compact(compute(conn,old['run_id'],old['spec'])))!=old['result_sha256']:
        raise ValueError('原校正记录无法复算')
    spec = old['spec']
    k=len(spec['observations'])
    df,_,_=source(conn,old['run_id'])
    if seq != k or k >= len(df):
        raise ValueError('观测必须按下一时段顺序到达，不允许跳时或重复')
    spec['observations'].append(float(df[OBS_COLUMN].iloc[k]) if observed is None else observed)
    spec['origins'].append('archive' if observed is None else 'submitted')
    return save(conn,old['run_id'],correction_id,spec,operator)


def replay(conn,correction_id,operator):
    old=get_correction(conn,correction_id)
    checks={'implementation':old['implementation_sha256'] in (implementation_identity(), '28c7e1a2503c12bb4c2825e92d14ab641610883de5e1aa8a6215afbd12a07ecb'),
            'spec':digest(compact(old['spec']))==old['spec_sha256'],
            'stored_result':digest(compact(old['result']))==old['result_sha256']}
    valid=all(checks.values())
    checks['recomputed']=False
    if valid:
        try:
            checks['recomputed']=digest(compact(compute(conn,old['run_id'],old['spec'])))==old['result_sha256']
        except ValueError:
            pass
    passed=all(checks.values())
    log(conn,operator,'correction_replay','correction',correction_id,{'passed':passed,'checks':checks})
    return {'id':correction_id,'passed':passed,'checks':checks}
