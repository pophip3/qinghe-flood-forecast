"""Immutable model release registry plus deterministic parameter-bound rollout."""
import hashlib
from .store import log,utc_now

def initialize(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS model_versions (
      id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
      engine_sha256 TEXT NOT NULL, parameter_version_id INTEGER REFERENCES parameter_versions(id),
      created_at TEXT NOT NULL, operator TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS model_rollout (
      id INTEGER PRIMARY KEY CHECK(id=1), stable_id INTEGER NOT NULL REFERENCES model_versions(id),
      candidate_id INTEGER REFERENCES model_versions(id), percent INTEGER NOT NULL CHECK(percent BETWEEN 0 AND 100),
      updated_at TEXT NOT NULL);
    """)
    from .service import engine_identity
    conn.execute("INSERT OR IGNORE INTO model_versions(name,engine_sha256,created_at,operator) VALUES(?,?,?,?)",
                 ("phase1-conservative-legacy",engine_identity(),utc_now(),"system-seed"))
    conn.execute("INSERT OR IGNORE INTO model_rollout SELECT 1,id,NULL,0,? FROM model_versions WHERE name='phase1-conservative-legacy'",(utc_now(),))

def get(conn,release_id):
    r=conn.execute("SELECT * FROM model_versions WHERE id=?",(release_id,)).fetchone()
    if not r: raise ValueError("模型版本不存在")
    return dict(r)

def register(conn,name,param_id,operator):
    from .service import engine_identity
    name=name.strip()
    if not name or len(name)>80: raise ValueError("模型版本名称无效")
    if conn.execute("SELECT 1 FROM model_versions WHERE name=?",(name,)).fetchone(): raise ValueError("模型版本名称已存在")
    if not conn.execute("SELECT 1 FROM parameter_versions WHERE id=? AND archived_at IS NULL",(param_id,)).fetchone(): raise ValueError("参数版本不存在或已归档")
    cur=conn.execute("INSERT INTO model_versions(name,engine_sha256,parameter_version_id,created_at,operator) VALUES(?,?,?,?,?)",
                     (name,engine_identity(),param_id,utc_now(),operator))
    log(conn,operator,"model_register","model_version",cur.lastrowid,{"parameter_version_id":param_id})
    return get(conn,cur.lastrowid)

def rollout(conn):
    return dict(conn.execute("SELECT * FROM model_rollout WHERE id=1").fetchone())

def configure(conn,stable,candidate,percent,operator):
    from .service import engine_identity
    if not 0<=percent<=100 or (candidate is None and percent) or candidate==stable:
        raise ValueError("灰度配置无效")
    for rid in [stable]+([candidate] if candidate is not None else []):
        r=get(conn,rid)
        if r["engine_sha256"]!=engine_identity(): raise ValueError("当前服务无法运行该模型实现")
        if r["parameter_version_id"] is not None and not conn.execute("SELECT 1 FROM parameter_versions WHERE id=? AND archived_at IS NULL",(r["parameter_version_id"],)).fetchone():
            raise ValueError("绑定参数已归档")
    before=rollout(conn)
    conn.execute("UPDATE model_rollout SET stable_id=?,candidate_id=?,percent=?,updated_at=? WHERE id=1",(stable,candidate,percent,utc_now()))
    after=rollout(conn)
    log(conn,operator,"model_rollout","model_version",stable,{"before":before,"after":after})
    return after

def select(conn,dataset_id,explicit_param):
    from .service import engine_identity
    cfg=rollout(conn)
    if explicit_param is not None:
        r=dict(conn.execute("SELECT * FROM model_versions WHERE name='phase1-conservative-legacy'").fetchone())
    else:
        bucket=int(hashlib.sha256(str(dataset_id).encode()).hexdigest()[:8],16)%100
        r=get(conn,cfg["candidate_id"] if cfg["candidate_id"] and bucket<cfg["percent"] else cfg["stable_id"])
        explicit_param=r["parameter_version_id"]
    if r["engine_sha256"] != engine_identity(): raise ValueError("已注册模型实现与当前服务不一致")
    return r["id"],explicit_param
