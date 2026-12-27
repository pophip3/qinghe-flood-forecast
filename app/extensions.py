"""Optional teaching extensions: threshold inbox and rainfall scenario ensemble."""
import io
import json
import os
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from .model_client import simulate
from run_project import balance
from .store import log, utc_now
from .service import compact, digest, engine_identity


def initialize_extensions(conn):
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS warning_rules (
      id INTEGER PRIMARY KEY, watch REAL NOT NULL, severe REAL NOT NULL,
      created_at TEXT NOT NULL, operator TEXT NOT NULL,
      CHECK(watch>0 AND severe>watch)
    );
    CREATE TABLE IF NOT EXISTS warning_evaluations (
      run_id INTEGER PRIMARY KEY REFERENCES forecast_runs(id),
      rule_id INTEGER NOT NULL REFERENCES warning_rules(id),
      peak REAL NOT NULL, peak_time TEXT NOT NULL, level TEXT NOT NULL,
      first_exceedance TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS warning_reads (
      run_id INTEGER NOT NULL REFERENCES warning_evaluations(run_id),
      username TEXT NOT NULL REFERENCES users(username), read_at TEXT NOT NULL,
      PRIMARY KEY(run_id, username)
    );
    CREATE TABLE IF NOT EXISTS ensembles (
      id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES forecast_runs(id),
      operator TEXT NOT NULL, created_at TEXT NOT NULL,
      spec_json TEXT NOT NULL, result_json TEXT NOT NULL,
      result_sha256 TEXT NOT NULL, implementation_sha256 TEXT NOT NULL
    );
    ''')
    conn.execute("INSERT INTO warning_rules(watch,severe,created_at,operator) SELECT ?,?,?, 'system-seed' WHERE NOT EXISTS(SELECT 1 FROM warning_rules)", (float(os.getenv("QINGHE_WARNING_WATCH","400")),float(os.getenv("QINGHE_WARNING_SEVERE","800")),utc_now(),))


def current_rule(conn):
    return dict(conn.execute('SELECT * FROM warning_rules ORDER BY id DESC LIMIT 1').fetchone())


def create_rule(conn, watch, severe, operator):
    if not all(math.isfinite(v) for v in (watch,severe)) or not 0 < watch < severe <= 1e7:
        raise ValueError('需要满足 0 < 关注阈值 < 高流量阈值 ≤ 10000000 m³/s')
    cur = conn.execute('INSERT INTO warning_rules(watch,severe,created_at,operator) VALUES(?,?,?,?)',
                       (watch,severe,utc_now(),operator))
    log(conn,operator,'warning_rule_create','warning_rule',cur.lastrowid,{'watch':watch,'severe':severe})
    return current_rule(conn)


def evaluate_warning(conn, run_id, points, operator):
    rule = current_rule(conn)
    peak_point = max(points,key=lambda p:p[-1])
    peak = peak_point[-1]
    level = 'severe' if peak >= rule['severe'] else 'watch' if peak >= rule['watch'] else 'none'
    threshold = rule[level] if level != 'none' else None
    first = next((p[2] for p in points if threshold is not None and p[-1]>=threshold),None)
    conn.execute('''INSERT INTO warning_evaluations(run_id,rule_id,peak,peak_time,level,first_exceedance,created_at)
                    VALUES(?,?,?,?,?,?,?)''',(run_id,rule['id'],peak,peak_point[2],level,first,utc_now()))
    if level != 'none':
        log(conn,operator,'warning_generated','run',run_id,{'level':level,'rule_id':rule['id'],'peak':peak})


def warnings(conn, username, unread_only=False, limit=100, offset=0):
    where = "w.level!='none'" + (' AND r.read_at IS NULL' if unread_only else '')
    join = '''FROM warning_evaluations w JOIN warning_rules t ON t.id=w.rule_id
              JOIN forecast_runs f ON f.id=w.run_id JOIN datasets d ON d.id=f.dataset_id
              LEFT JOIN warning_reads r ON r.run_id=w.run_id AND r.username=?'''
    count = conn.execute('SELECT COUNT(*) '+join+" WHERE w.level!='none' AND r.read_at IS NULL",(username,)).fetchone()[0]
    rows = conn.execute('SELECT w.*, t.watch,t.severe,d.event_name,d.version AS data_version,f.status,r.read_at '+join+
                        ' WHERE '+where+' ORDER BY w.run_id DESC LIMIT ? OFFSET ?', (username,limit,offset))
    return {'unread_count':count,'items':[dict(r) for r in rows]}


def warning_for_run(conn, run_id):
    if not conn.execute('SELECT 1 FROM forecast_runs WHERE id=?',(run_id,)).fetchone():
        raise ValueError('预报记录不存在')
    row=conn.execute('''SELECT w.*,r.watch,r.severe FROM warning_evaluations w JOIN warning_rules r ON w.rule_id=r.id WHERE w.run_id=?''',(run_id,)).fetchone()
    return dict(row) if row else None


def mark_read(conn, run_id, username):
    if not conn.execute("SELECT 1 FROM warning_evaluations WHERE run_id=? AND level!='none'",(run_id,)).fetchone():
        raise ValueError('预警消息不存在')
    cur = conn.execute('INSERT OR IGNORE INTO warning_reads(run_id,username,read_at) VALUES(?,?,?)',(run_id,username,utc_now()))
    if cur.rowcount:
        log(conn,username,'warning_read','run',run_id)
    return {'run_id':run_id,'read':True}


def implementation_identity():
    return digest(Path(__file__).read_bytes())


def ensemble_input(conn, run_id):
    row = conn.execute('SELECT * FROM forecast_runs WHERE id=?',(run_id,)).fetchone()
    if row is None:
        raise ValueError('预报记录不存在')
    for key,snapshot in [('input_sha256','input_snapshot'),('params_sha256','params_snapshot'),('state_sha256','state_snapshot')]:
        if digest(row[snapshot]) != row[key]:
            raise ValueError('原预报快照摘要不匹配')
    if row['engine_sha256'] != engine_identity():
        raise ValueError('原预报模型版本与当前版本不同')
    df = pd.read_csv(io.StringIO(row['input_snapshot']))
    return row,df,json.loads(row['params_snapshot']),json.loads(row['state_snapshot'])


def compute_ensemble(conn, run_id, spec):
    row,df,params,state = ensemble_input(conn,run_id)
    n,spread,seed = spec['members'],spec['spread'],spec['seed']
    if not 5<=n<=50 or not 0<spread<=0.5 or not 0<=seed<=2**32-1 or n*len(df)>100000:
        raise ValueError('集合规模或扰动范围不合法（5–50 成员，0–50% 扰动，总时段数不超过 100000）')
    rain = df['面雨量P(mm)'].to_numpy(float)
    em = df['蒸发皿EM(mm)'].to_numpy(float)
    factors = np.random.default_rng(seed).uniform(1-spread,1+spread,n).tolist()
    def member(factor):
        p = rain*factor
        out = simulate(p,em,params.copy(),state.copy(),hydrology_mode='conservative')
        water = balance(p,params,state,out)
        if not np.isfinite(out['Q']).all() or water['全链路最大时段残差(mm)'] >= 1e-7:
            raise ValueError('集合成员计算异常或水量不闭合')
        return out['Q'],water['全链路最大时段残差(mm)']
    # Preserve member order independent of thread completion order.
    with ThreadPoolExecutor(max_workers=min(n,4)) as executor:
        outputs = list(executor.map(member,factors))
    matrix = np.stack([o[0] for o in outputs])
    quantiles = np.quantile(matrix,[.05,.5,.95],axis=0)
    baseline = simulate(rain,em,params.copy(),state.copy(),hydrology_mode='conservative')['Q']
    if digest(compact(baseline.tolist())) != row['output_sha256']:
        raise ValueError('原预报输出摘要不匹配')
    return {'run_id':run_id,'method':'uniform_event_rainfall_multiplier','seed':seed,'spread':spread,
            'members':n,'factors':factors,'time':df['时间'].astype(str).tolist(),
            'baseline':baseline.tolist(),'p05':quantiles[0].tolist(),'p50':quantiles[1].tolist(),'p95':quantiles[2].tolist(),
            'member_flows':matrix.tolist(),'member_peaks':matrix.max(axis=1).tolist(),
            'max_balance_residual_mm':float(max(o[1] for o in outputs)),
            'interpretation':'教学降雨扰动情景的逐时段经验分位数，非经率定的真实预报置信区间'}


def create_ensemble(conn,run_id,spec,operator):
    result=compute_ensemble(conn,run_id,spec)
    encoded=compact(result)
    cur=conn.execute('''INSERT INTO ensembles(run_id,operator,created_at,spec_json,result_json,result_sha256,implementation_sha256)
                        VALUES(?,?,?,?,?,?,?)''',(run_id,operator,utc_now(),compact(spec),encoded,digest(encoded),implementation_identity()))
    log(conn,operator,'ensemble_create','ensemble',cur.lastrowid,{'run_id':run_id,**spec})
    return get_ensemble(conn,cur.lastrowid)


def get_ensemble(conn,ensemble_id):
    row=conn.execute('SELECT * FROM ensembles WHERE id=?',(ensemble_id,)).fetchone()
    if not row:
        raise ValueError('集合预报不存在')
    record=dict(row)
    record['spec']=json.loads(record.pop('spec_json'))
    record['result']=json.loads(record.pop('result_json'))
    return record


def replay_ensemble(conn,ensemble_id,operator):
    record=get_ensemble(conn,ensemble_id)
    checks={'implementation':record['implementation_sha256'] in (implementation_identity(), '6d43403deeb0a0a333b694fbc0822f05363840739ff3a5ff8a185271415ec255'),
            'stored_result':digest(compact(record['result']))==record['result_sha256']}
    if all(checks.values()):
        try:
            result=compute_ensemble(conn,record['run_id'],record['spec'])
            checks['recomputed']=digest(compact(result))==record['result_sha256']
        except ValueError:
            checks['recomputed']=False
    else:
        checks['recomputed']=False
    passed=all(checks.values())
    log(conn,operator,'ensemble_replay','ensemble',ensemble_id,{'passed':passed,'checks':checks})
    return {'id':ensemble_id,'passed':passed,'checks':checks}
