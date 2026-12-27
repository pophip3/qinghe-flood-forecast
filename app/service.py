"""数据、参数方案、洪水预报与留痕业务逻辑。"""
import hashlib
import io
import json
import math
from functools import lru_cache
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from qinghe_xaj import PARAM_NAMES, load_params
from .model_client import simulate
import os
from run_project import balance, metrics_for
from .config import ROOT
from .qc import validate_csv, initial_state
from .store import log, utc_now, dict_row


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=1)
def engine_identity():
    paths = sorted((ROOT / 'qinghe_xaj').glob('*.py')) + [ROOT / 'run_project.py']
    sha = hashlib.sha256()
    for path in paths:
        sha.update(str(path.relative_to(ROOT)).encode())
        sha.update(path.read_bytes())
    return sha.hexdigest()


def engine_version():
    import platform
    return compact({'model': 'phase1-conservative', 'python': platform.python_version(),
                    'numpy': np.__version__, 'pandas': pd.__version__})


def import_dataset(conn, event_name, filename, data, operator="student", source="upload", state=None):
    if not event_name or len(event_name) > 64 or not all(x.isalnum() or x in "_-" for x in event_name):
        raise ValueError("事件编号只能使用 1-64 位字母、数字、下划线或短横线")
    df, issues, content = validate_csv(data)
    try:
        state_values = initial_state(event_name, state)
    except (ValueError, TypeError) as exc:
        issues.append({"code": "initial_state", "row_no": None, "message": str(exc)})
        state_values = None
    status = "rejected" if issues else "accepted"
    cur = conn.execute("""INSERT INTO ingestions(event_name,file_name,uploaded_at,sha256,status,issue_count,source)
                          VALUES(?,?,?,?,?,?,?)""",
                       (event_name, filename[:120], utc_now(), digest(data), status, len(issues), source))
    ingest_id = cur.lastrowid
    if len(data) <= 2_000_000:
        conn.execute("UPDATE ingestions SET raw_content=?,hash_scope='full' WHERE id=?", (data, ingest_id))
    else:
        conn.execute("UPDATE ingestions SET hash_scope='prefix' WHERE id=?", (ingest_id,))
    for item in issues:
        conn.execute("INSERT INTO qc_issues(ingestion_id,code,row_no,message) VALUES(?,?,?,?)",
                     (ingest_id, item["code"], item["row_no"], item["message"]))
    dataset_id = None
    version = None
    if not issues:
        version = conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM datasets WHERE event_name=?", (event_name,)).fetchone()[0]
        new = conn.execute("""INSERT INTO datasets(ingestion_id,event_name,version,created_at,csv_text,initial_state_json,sha256)
                              VALUES(?,?,?,?,?,?,?)""",
                           (ingest_id, event_name, version, utc_now(), content, compact(state_values), digest(data)))
        dataset_id = new.lastrowid
    log(conn, operator, "data_import", "ingestion", ingest_id,
        {"event": event_name, "status": status, "dataset_id": dataset_id, "issues": len(issues)})
    return {"ingestion_id": ingest_id, "dataset_id": dataset_id, "event_name": event_name,
            "version": version, "status": status, "issue_count": len(issues), "issues": issues}


def parameter_bounds():
    df = pd.read_csv(ROOT / "params_initial.csv")
    return {str(row["参数"]): tuple(float(x) for x in str(row["参考范围"]).split("~")) for _, row in df.iterrows()}


def validate_params(params):
    if set(params) != set(PARAM_NAMES):
        raise ValueError("必须完整提供 16 个模型参数")
    vals = {k: float(params[k]) for k in PARAM_NAMES}
    bounds = parameter_bounds()
    for k, v in vals.items():
        low, high = bounds[k]
        if not math.isfinite(v) or not low <= v <= high:
            raise ValueError(f"参数 {k} 不在允许范围 [{low}, {high}]")
    # 与一期课程数据的已知初始状态相容。
    if vals["WUM"] < 20 or vals["SM"] < 25:
        raise ValueError("WUM 至少 20mm、SM 至少 25mm，避免截断课程初始蓄量")
    if vals["KI"] + vals["KG"] > 0.7:
        raise ValueError("KI + KG 不能超过 0.7")
    if vals["KE"] * vals["X"] > 3 or vals["KE"] * (1 - vals["X"]) < 3:
        raise ValueError("马斯京根系数不满足 6 小时时步的非负条件")
    return vals


def create_parameter_version(conn, scenario, changes, base_id=None, operator="student", activate=False):
    scenario = scenario.strip()
    if not scenario or len(scenario) > 60:
        raise ValueError("方案名称必须为 1-60 个字符")
    if base_id is None:
        row = conn.execute("SELECT * FROM parameter_versions WHERE is_active=1").fetchone()
    else:
        row = conn.execute("SELECT * FROM parameter_versions WHERE id=?", (base_id,)).fetchone()
    if not row or row["archived_at"]:
        raise ValueError("没有可作为基础的有效参数版本")
    if any(k not in PARAM_NAMES for k in changes):
        raise ValueError("存在未知模型参数")
    params = json.loads(row["params_json"])
    params.update(changes)
    params = validate_params(params)
    version = conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM parameter_versions WHERE scenario=?", (scenario,)).fetchone()[0]
    if activate:
        conn.execute("UPDATE parameter_versions SET is_active=0")
    cur = conn.execute("""INSERT INTO parameter_versions(scenario,version,params_json,sha256,based_on,is_active,created_at)
                          VALUES(?,?,?,?,?,?,?)""",
                       (scenario, version, compact(params), digest(compact(params)), row["id"], int(activate), utc_now()))
    log(conn, operator, "parameter_create", "parameter_version", cur.lastrowid, {"scenario": scenario, "version": version, "changes": changes})
    return {"id": cur.lastrowid, "scenario": scenario, "version": version, "is_active": bool(activate), "params": params}


def activate_params(conn, version_id, operator="student"):
    row = conn.execute("SELECT * FROM parameter_versions WHERE id=?", (version_id,)).fetchone()
    if not row or row["archived_at"]:
        raise ValueError("参数版本不存在或已归档")
    conn.execute("UPDATE parameter_versions SET is_active=0")
    conn.execute("UPDATE parameter_versions SET is_active=1 WHERE id=?", (version_id,))
    log(conn, operator, "parameter_activate", "parameter_version", version_id)


def archive_params(conn, version_id, operator):
    row = conn.execute('SELECT * FROM parameter_versions WHERE id=?', (version_id,)).fetchone()
    if not row or row['archived_at']:
        raise ValueError('参数版本不存在或已归档')
    if row['is_active']:
        raise ValueError('当前生效方案不能删除，请先切换')
    if conn.execute('SELECT 1 FROM schedules WHERE parameter_version_id=? AND enabled=1', (version_id,)).fetchone():
        raise ValueError('该版本正在被定时任务使用，请先停用任务')
    if conn.execute("SELECT 1 FROM model_versions v JOIN model_rollout r ON v.id IN (r.stable_id,r.candidate_id) WHERE v.parameter_version_id=?",(version_id,)).fetchone():
        raise ValueError("参数正在被模型发布配置引用")
    conn.execute('UPDATE parameter_versions SET archived_at=?,archived_by=? WHERE id=?', (utc_now(), operator, version_id))
    log(conn, operator, 'parameter_archive', 'parameter_version', version_id)
    return {'id': version_id, 'archived': True}


def run_forecast(conn, dataset_id, parameter_version_id=None, operator="student", trigger="manual"):
    dataset = conn.execute("SELECT * FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if not dataset:
        raise ValueError("数据版本不存在")
    from .releases import select
    model_version_id, parameter_version_id = select(conn,dataset_id,parameter_version_id)
    if parameter_version_id is None:
        pv = conn.execute("SELECT * FROM parameter_versions WHERE is_active=1").fetchone()
    else:
        pv = conn.execute("SELECT * FROM parameter_versions WHERE id=?", (parameter_version_id,)).fetchone()
    if not pv or pv["archived_at"]:
        raise ValueError("参数版本不存在、未激活或已归档")
    df = pd.read_csv(io.StringIO(dataset["csv_text"]))
    params = json.loads(pv["params_json"])
    state = json.loads(dataset["initial_state_json"])
    for key in ('WU','WL','WD','S'):
        cap = 'SM' if key == 'S' else key + 'M'
        if state[key] > params[cap]:
            raise ValueError(f'初始状态 {key} 超过参数 {cap} 的容量，请选择相容方案')
    p = df["面雨量P(mm)"].to_numpy(float)
    em = df["蒸发皿EM(mm)"].to_numpy(float)
    output = simulate(p, em, params, state, hydrology_mode="conservative")
    metrics = metrics_for(df, output)
    water = balance(p, params, state, output)
    qsim = output["Q"].tolist()
    out_sha = digest(compact(qsim))
    if not all(math.isfinite(x) for x in metrics.values()) or not np.isfinite(output["Q"]).all():
        raise ValueError("模拟流量包含非有限值")
    cur = conn.execute("""INSERT INTO forecast_runs(dataset_id,parameter_version_id,created_at,status,triggered_by,operator,
                        input_snapshot,params_snapshot,state_snapshot,metrics_json,balance_json,output_sha256)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (dataset_id, pv["id"], utc_now(), "completed", trigger, operator,
                        dataset["csv_text"], compact(params), compact(state), compact(metrics), compact(water), out_sha))
    run_id = cur.lastrowid
    conn.execute("""UPDATE forecast_runs SET input_sha256=?,params_sha256=?,state_sha256=?,
                    engine_sha256=?,engine_version=?,model_version_id=? WHERE id=?""",
                 (digest(dataset['csv_text']),digest(compact(params)),digest(compact(state)),
                  engine_identity(),engine_version(),model_version_id,run_id))
    points = [(run_id, i, str(df["时间"].iloc[i]), float(p[i]), float(em[i]),
               float(df["实测流量Q(m3/s)"].iloc[i]), float(qsim[i])) for i in range(len(df))]
    conn.executemany("""INSERT INTO forecast_points(run_id,seq,time_label,rainfall,evaporation,observed,simulated)
                        VALUES(?,?,?,?,?,?,?)""", points)
    from .extensions import evaluate_warning
    evaluate_warning(conn, run_id, points, operator)
    log(conn, operator, "forecast_create", "run", run_id,
        {"event": dataset["event_name"], "dataset_id": dataset_id, "parameter_version_id": pv["id"],
         "trigger": trigger, "dc": metrics["DC"], "balance": water["水量检验"]})
    return get_run(conn, run_id, include_points=False)


def get_run(conn, run_id, include_points=True):
    row = conn.execute("""SELECT r.*, d.event_name, d.version AS data_version,
                           p.scenario, p.version AS parameter_version
                           FROM forecast_runs r
                           JOIN datasets d ON r.dataset_id=d.id
                           JOIN parameter_versions p ON r.parameter_version_id=p.id
                           WHERE r.id=?""", (run_id,)).fetchone()
    if row is None:
        raise ValueError("预报记录不存在")
    value = dict(row)
    for key in ("metrics_json", "balance_json"):
        value[key[:-5]] = json.loads(value.pop(key))
    for key in ("input_snapshot", "params_snapshot", "state_snapshot"):
        value.pop(key)
    if include_points:
        value['reviews'] = [dict(r) for r in conn.execute('SELECT * FROM reviews WHERE run_id=? ORDER BY id', (run_id,))]
        value["points"] = [dict(r) for r in conn.execute(
          "SELECT seq,time_label,rainfall,evaporation,observed,simulated FROM forecast_points WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()]
    return value


def review_event(conn, run_id, action, operator, note):
    conn.execute('INSERT INTO reviews(run_id,action,operator,note,created_at) VALUES(?,?,?,?,?)',
                 (run_id, action, operator, note, utc_now()))
    log(conn, operator, action, 'run', run_id, {'note': note})


def submit_forecast(conn, run_id, operator, note=''):
    row = conn.execute('SELECT * FROM forecast_runs WHERE id=?', (run_id,)).fetchone()
    if not row or row['status'] not in ('completed', 'rejected'):
        raise ValueError('只有已计算或退回的预报可以提交审核')
    conn.execute("UPDATE forecast_runs SET status='pending',submitted_by=? WHERE id=?", (operator, run_id))
    review_event(conn, run_id, 'forecast_submit', operator, note)
    return get_run(conn, run_id, include_points=False)


def sign_forecast(conn, run_id, operator, note=''):
    row = conn.execute('SELECT * FROM forecast_runs WHERE id=?', (run_id,)).fetchone()
    if not row or row['status'] != 'pending':
        raise ValueError('只有待审核的预报可以签发')
    if operator in (row['operator'], row['submitted_by']):
        raise ValueError('计算人或提交人不能审核自己的预报')
    metric = json.loads(row['metrics_json'])
    water = json.loads(row['balance_json'])
    if metric['DC'] < float(os.getenv('QINGHE_SIGN_MIN_DC','0.85')) or water['水量检验'] != '通过（严格数值容差）':
        raise ValueError('DC 或水量平衡未达到课程签发门槛')
    if not replay_forecast(conn, run_id, operator)['passed']:
        raise ValueError('快照复算未通过，不能签发')
    conn.execute("UPDATE forecast_runs SET status='issued', signed_at=?, signer=?, sign_note=? WHERE id=?",
                 (utc_now(), operator, note, run_id))
    review_event(conn, run_id, 'forecast_issue', operator, note)
    from .notifications import enqueue
    from .extensions import warning_for_run
    product = get_run(conn, run_id)
    enqueue(conn,f"issued:{run_id}","issued_product",product)
    warning=warning_for_run(conn,run_id)
    if warning and warning["level"]!="none":
        enqueue(conn,f"warning:{run_id}","flood_warning",{"event_name":product["event_name"],
            "status":"issued","warning":warning})
    return get_run(conn, run_id, include_points=False)


def reject_forecast(conn, run_id, operator, note):
    row = conn.execute('SELECT * FROM forecast_runs WHERE id=?', (run_id,)).fetchone()
    if not row or row['status'] != 'pending':
        raise ValueError('只有待审核的预报可以退回')
    if operator in (row['operator'], row['submitted_by']):
        raise ValueError('计算人或提交人不能审核自己的预报')
    if not note.strip():
        raise ValueError('退回时必须填写原因')
    conn.execute("UPDATE forecast_runs SET status='rejected' WHERE id=?", (run_id,))
    review_event(conn, run_id, 'forecast_reject', operator, note)
    return get_run(conn, run_id, include_points=False)


def snapshot(conn, run_id):
    row = conn.execute('SELECT * FROM forecast_runs WHERE id=?', (run_id,)).fetchone()
    if not row:
        raise ValueError('预报记录不存在')
    return {'run_id': run_id, 'dataset_id': row['dataset_id'], 'parameter_version_id': row['parameter_version_id'], 'model_version_id': row['model_version_id'],
            'input_csv': row['input_snapshot'], 'params': json.loads(row['params_snapshot']),
            'initial_state': json.loads(row['state_snapshot']),
            'hashes': {k: row[k] for k in ('input_sha256','params_sha256','state_sha256','engine_sha256','output_sha256')},
            'engine_version': json.loads(row['engine_version']) if row['engine_version'] else None}


def replay_forecast(conn, run_id, operator="student"):
    row = conn.execute("SELECT * FROM forecast_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise ValueError("预报记录不存在")
    checks = {name: row[name] is not None and digest(row[source]) == row[name]
              for name, source in [('input_sha256','input_snapshot'),('params_sha256','params_snapshot'),('state_sha256','state_snapshot')]}
    checks['engine_sha256'] = row['engine_sha256'] == engine_identity()
    pred = None
    if all(checks.values()):
        df = pd.read_csv(io.StringIO(row['input_snapshot']))
        params, state = json.loads(row['params_snapshot']), json.loads(row['state_snapshot'])
        p = df['面雨量P(mm)'].to_numpy(float)
        output = simulate(p, df['蒸发皿EM(mm)'].to_numpy(float), params, state, hydrology_mode='conservative')
        pred = output['Q']
        checks['metrics'] = compact(metrics_for(df, output)) == row['metrics_json']
        checks['balance'] = compact(balance(p, params, state, output)) == row['balance_json']
    points = list(conn.execute('SELECT seq,time_label,rainfall,evaporation,observed,simulated FROM forecast_points WHERE run_id=? ORDER BY seq', (run_id,)))
    expected = np.array([r['simulated'] for r in points])
    err = float(np.max(np.abs(pred - expected))) if pred is not None and len(pred) == len(expected) and len(expected) else None
    checks['output_sha256'] = bool(pred is not None and digest(compact(pred.tolist())) == row['output_sha256']
                                    and digest(compact(expected.tolist())) == row['output_sha256'])
    checks['point_metadata'] = bool(pred is not None and len(points)==len(df) and all(
        point['seq']==i and point['time_label']==str(df['时间'].iloc[i])
        and point['rainfall']==float(df['面雨量P(mm)'].iloc[i])
        and point['evaporation']==float(df['蒸发皿EM(mm)'].iloc[i])
        and point['observed']==float(df['实测流量Q(m3/s)'].iloc[i]) for i,point in enumerate(points)))
    passed = bool(err is not None and np.isfinite(err) and err < 1e-8 and all(checks.values()))
    if err is not None and not np.isfinite(err):
        err = None
    log(conn, operator, 'forecast_replay', 'run', run_id, {'pass': passed, 'max_abs_error': err, 'checks': checks})
    return {'run_id':run_id,'passed':passed,'max_abs_error_m3s':err,'snapshot_sha256':row['output_sha256'],'checks':checks}


def create_schedule(conn, dataset_id, param_id=None, minutes=60, operator="student"):
    if not 1 <= int(minutes) <= 10080:
        raise ValueError("定时间隔必须为 1-10080 分钟")
    if not conn.execute("SELECT id FROM datasets WHERE id=?", (dataset_id,)).fetchone():
        raise ValueError("数据版本不存在")
    if param_id is None:
        row = conn.execute('SELECT id FROM parameter_versions WHERE is_active=1 AND archived_at IS NULL').fetchone()
        param_id = row['id'] if row else None
    if param_id is None or not conn.execute('SELECT id FROM parameter_versions WHERE id=? AND archived_at IS NULL', (param_id,)).fetchone():
        raise ValueError('参数版本不存在或已归档')
    now = datetime.now(timezone.utc)
    cur = conn.execute("""INSERT INTO schedules(dataset_id,parameter_version_id,interval_minutes,next_run_utc,enabled,created_at)
                          VALUES(?,?,?,?,1,?)""",
                       (dataset_id, param_id, minutes, (now+timedelta(minutes=minutes)).isoformat(timespec="seconds"), now.isoformat(timespec="seconds")))
    log(conn, operator, "schedule_create", "schedule", cur.lastrowid, {"minutes": minutes, "dataset_id": dataset_id})
    return dict(conn.execute("SELECT * FROM schedules WHERE id=?", (cur.lastrowid,)).fetchone())


def process_due_schedules(conn):
    now = datetime.now(timezone.utc)
    schedules = conn.execute("SELECT * FROM schedules WHERE enabled=1 AND next_run_utc<=?", (now.isoformat(timespec="seconds"),)).fetchall()
    results = []
    for schedule in schedules:
        conn.execute("SAVEPOINT scheduled_run")
        try:
            run = run_forecast(conn, schedule["dataset_id"], schedule["parameter_version_id"], "system-scheduler", "schedule")
            run_id = run["id"]
            results.append(run_id)
            conn.execute("RELEASE scheduled_run")
        except Exception as exc:
            conn.execute("ROLLBACK TO scheduled_run")
            conn.execute("RELEASE scheduled_run")
            run_id = None
            log(conn, "system-scheduler", "schedule_error", "schedule", schedule["id"], {"error": str(exc)[:200]})
        conn.execute("UPDATE schedules SET next_run_utc=?,last_run_id=? WHERE id=?",
                     ((now+timedelta(minutes=schedule["interval_minutes"])).isoformat(timespec="seconds"), run_id, schedule["id"]))
    return results


def seed_demo(conn):
    if not conn.execute("SELECT 1 FROM parameter_versions LIMIT 1").fetchone():
        params = validate_params(load_params(ROOT / "params_calibrated.csv"))
        conn.execute("""INSERT INTO parameter_versions(scenario,version,params_json,sha256,based_on,is_active,created_at)
                        VALUES(?,?,?,?,NULL,1,?)""",
                     ("一期冻结方案", 1, compact(params), digest(compact(params)), utc_now()))
    for i in range(1, 5):
        event_name = f"event{i}"
        if not conn.execute("SELECT 1 FROM datasets WHERE event_name=? LIMIT 1", (event_name,)).fetchone():
            file = ROOT / "events" / f"{event_name}.csv"
            result = import_dataset(conn, event_name, file.name, file.read_bytes(), "system-seed", "demo")
            if result["status"] != "accepted":
                raise RuntimeError(f"演示数据 {event_name} 校验失败：{result['issues'][:3]}")
