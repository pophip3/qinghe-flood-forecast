"""二期可运行演示系统：REST API、SQLite、预报调度与本地 Web 页面。"""
import asyncio
import json
import csv
import io
from contextlib import asynccontextmanager
from pathlib import Path

import pandas as pd
from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .config import ROOT, database_path
from .store import connect, initialize, log
from .auth import authenticated, require_roles, seed_users, login, bearer, token_hash
from . import service, extensions, correction, releases, inspection, model_client, notifications


VERSION = '1.2.0'
WRITE = require_roles('admin', 'forecaster')
MANAGE = require_roles('admin')
REVIEW = require_roles('reviewer', 'admin')


class ModelReleaseInput(BaseModel):
    name: str = Field(min_length=1,max_length=80)
    parameter_version_id: int = Field(gt=0)

class RolloutInput(BaseModel):
    stable_id: int = Field(gt=0)
    candidate_id: int | None = Field(default=None,gt=0)
    percent: int = Field(default=0,ge=0,le=100)

class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class ForecastInput(BaseModel):
    dataset_id: int = Field(gt=0)
    parameter_version_id: int | None = None


class ParamInput(BaseModel):
    scenario: str = Field(min_length=1, max_length=60)
    base_id: int | None = None
    changes: dict[str, float] = Field(default_factory=dict)
    activate: bool = False


class ScheduleInput(BaseModel):
    dataset_id: int = Field(gt=0)
    parameter_version_id: int | None = None
    interval_minutes: int = Field(ge=1, le=10080)


class ToggleInput(BaseModel):
    enabled: bool


class WarningRuleInput(BaseModel):
    watch: float = Field(gt=0, le=1e7, allow_inf_nan=False)
    severe: float = Field(gt=0, le=1e7, allow_inf_nan=False)


class EnsembleInput(BaseModel):
    members: int = Field(default=20, ge=5, le=50)
    spread: float = Field(default=0.2, gt=0, le=0.5, allow_inf_nan=False)
    seed: int = Field(default=47, ge=0, le=2**32-1)


class CorrectionInput(BaseModel):
    observed_steps: int = Field(default=12, ge=0, le=5000)
    gain: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)


class ObservationInput(BaseModel):
    seq: int = Field(ge=0, le=4999)
    observed: float | None = Field(default=None, ge=0, le=1e7, allow_inf_nan=False)


class SignInput(BaseModel):
    note: str = Field(default="", max_length=200)


def poll_schedules(path):
    with connect(path, write=True) as conn:
        return service.process_due_schedules(conn)


async def scheduler_loop(path):
    while True:
        await asyncio.sleep(15)
        try:
            await asyncio.to_thread(poll_schedules, path)
        except Exception as exc:
            # 失败不会阻止下一轮轮询；生产系统应接入集中告警。
            print(f"[scheduler] {type(exc).__name__}: {exc}", flush=True)


async def quality_loop(path):
    while True:
        try:
            await asyncio.to_thread(inspection.poll,path)
        except Exception as exc:
            print(f"[quality-scheduler] {type(exc).__name__}: {exc}",flush=True)
        await asyncio.sleep(5)

async def notification_loop(path):
    while True:
        try:
            await asyncio.to_thread(notifications.poll,path)
        except Exception as exc:
            print(f"[notification-scheduler] {type(exc).__name__}",flush=True)
        await asyncio.sleep(2)

def create_app(db_path=None, scheduler=True):
    db_path = Path(db_path or database_path()).resolve()

    @asynccontextmanager
    async def lifespan(app):
        initialize(db_path)
        with connect(db_path, write=True) as conn:
            service.seed_demo(conn)
            seed_users(conn)
        task = asyncio.create_task(scheduler_loop(db_path)) if scheduler else None
        qc_task = asyncio.create_task(quality_loop(db_path)) if scheduler else None
        notice_task = asyncio.create_task(notification_loop(db_path)) if scheduler else None
        try:
            yield
        finally:
            for item in (task,qc_task,notice_task):
                if item:
                    item.cancel()
                    try:
                        await item
                    except asyncio.CancelledError:
                        pass

    app = FastAPI(title="青河流域洪水预报系统（二期）", description="课程演示 REST API；使用一期模型与教学模拟数据。", version=VERSION, lifespan=lifespan)
    app.state.db_path = db_path
    router = APIRouter(prefix="/api", dependencies=[Depends(authenticated)])

    def fail(exc):
        return HTTPException(status_code=503 if isinstance(exc, model_client.ModelUnavailable) else 400, detail=str(exc))

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(ROOT / "app" / "static" / "index.html")

    @app.get("/assets/{filename}", include_in_schema=False)
    def static(filename: str):
        if filename not in {"style.css", "site.js"}:
            raise HTTPException(404)
        return FileResponse(ROOT / "app" / "static" / filename)

    @app.get("/health")
    def health(request: Request):
        with connect(request.app.state.db_path) as conn:
            conn.execute("SELECT 1").fetchone()
        model = model_client.status()
        payload = {"status":model["status"],"service":"qinghe-flood","version":VERSION,"model":model}
        if model["status"] != "ok":
            from fastapi.responses import JSONResponse
            return JSONResponse(payload,status_code=503)
        return payload

    @app.post('/api/auth/login', tags=['authentication'])
    def login_route(request: Request, body: LoginInput):
        with connect(request.app.state.db_path, write=True) as conn:
            return login(conn, body.username, body.password)

    @router.get('/auth/me', tags=['authentication'])
    def me(user=Depends(authenticated)):
        return user

    @router.post('/auth/logout', tags=['authentication'])
    def logout(request: Request, user=Depends(authenticated), credentials=Depends(bearer)):
        with connect(request.app.state.db_path, write=True) as conn:
            conn.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash(credentials.credentials),))
            log(conn, user['username'], 'logout', 'user', None)
        return {'status':'ok'}

    @router.get("/overview")
    def overview(request: Request):
        with connect(request.app.state.db_path) as conn:
            counts = {k: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                      for k, table in (("datasets","datasets"),("runs","forecast_runs"),
                                       ("issued","forecast_runs WHERE status='issued'"),
                                       ("quality_issues","qc_issues"),("scenarios","parameter_versions"))}
            active = conn.execute("SELECT id,scenario,version FROM parameter_versions WHERE is_active=1").fetchone()
            recent = conn.execute("SELECT id,created_at,status FROM forecast_runs ORDER BY id DESC LIMIT 1").fetchone()
        return {**counts, "active_parameter": dict(active) if active else None,
                "latest_run": dict(recent) if recent else None, "dataset_kind": "课程教学模拟数据"}

    @router.get("/datasets")
    def datasets(request: Request):
        with connect(request.app.state.db_path) as conn:
            rows = conn.execute("""SELECT d.id,d.event_name,d.version,d.created_at,d.sha256,
                                   i.source,i.file_name FROM datasets d JOIN ingestions i ON d.ingestion_id=i.id
                                   ORDER BY d.id DESC""").fetchall()
        return [dict(x) for x in rows]

    @router.get("/ingestions")
    def ingestions(request: Request):
        with connect(request.app.state.db_path) as conn:
            rows = [dict(x) for x in conn.execute("SELECT id,event_name,file_name,uploaded_at,sha256,status,issue_count,source,hash_scope,raw_content IS NOT NULL AS has_raw FROM ingestions ORDER BY id DESC LIMIT 50").fetchall()]
            for r in rows:
                r["issues"] = [dict(x) for x in conn.execute(
                    "SELECT code,row_no,message FROM qc_issues WHERE ingestion_id=? ORDER BY id LIMIT 20", (r["id"],))]
        return rows

    @router.get('/ingestions/{ingestion_id}/raw')
    def ingestion_raw(request: Request, ingestion_id: int):
        with connect(request.app.state.db_path) as conn:
            row = conn.execute('SELECT raw_content FROM ingestions WHERE id=?',(ingestion_id,)).fetchone()
        if not row or row['raw_content'] is None:
            raise HTTPException(404, '未保存原文件（旧版本或超出大小限制）')
        return Response(row['raw_content'], media_type='application/octet-stream',
                        headers={'Content-Disposition':f'attachment; filename="ingestion-{ingestion_id}.csv"'})

    @router.post("/datasets/import")
    async def import_file(request: Request, event_name: str = Form(...),
                          file: UploadFile = File(...), initial_state_json: str | None = Form(None),
                          x_operator: str = Depends(WRITE)):
        data = await file.read(2_000_001)
        state = None
        if initial_state_json:
            try:
                state = json.loads(initial_state_json)
            except ValueError:
                raise HTTPException(422, detail="初始状态 JSON 不合法")
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.import_dataset(conn, event_name.strip(), file.filename or "upload.csv", data, x_operator, state=state)
            except (ValueError, TypeError) as exc:
                raise fail(exc)

    @router.get("/datasets/{dataset_id}/rows")
    def dataset_rows(request: Request, dataset_id: int, offset: int = Query(0, ge=0), limit: int = Query(150, ge=1, le=500)):
        with connect(request.app.state.db_path) as conn:
            row = conn.execute("SELECT csv_text FROM datasets WHERE id=?", (dataset_id,)).fetchone()
        if not row:
            raise HTTPException(404, detail="数据版本不存在")
        df = pd.read_csv(io.StringIO(row["csv_text"]), dtype=str, keep_default_na=False)
        return {"count": len(df), "columns": list(df.columns), "offset": offset, "rows": df.iloc[offset:offset+limit].to_dict(orient="records")}

    @router.get("/parameters")
    def parameters(request: Request):
        with connect(request.app.state.db_path) as conn:
            rows = [dict(x) for x in conn.execute("SELECT * FROM parameter_versions ORDER BY id DESC")]
        for row in rows:
            row["params"] = json.loads(row.pop("params_json"))
        return rows

    @router.post("/parameters")
    def create_parameters(request: Request, body: ParamInput, x_operator: str = Depends(MANAGE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.create_parameter_version(conn, body.scenario, body.changes, body.base_id, x_operator, body.activate)
            except (ValueError, TypeError) as exc:
                raise fail(exc)

    @router.post("/parameters/{version_id}/activate")
    def activate(request: Request, version_id: int, x_operator: str = Depends(MANAGE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                service.activate_params(conn, version_id, x_operator)
            except ValueError as exc:
                raise fail(exc)
        return {"activated_id": version_id}

    @router.delete('/parameters/{version_id}')
    def archive_parameter(request: Request, version_id: int, operator: str = Depends(MANAGE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.archive_params(conn, version_id, operator)
            except ValueError as exc:
                raise fail(exc)

    @router.get("/parameters/compare/{left}/{right}")
    def compare(request: Request, left: int, right: int):
        with connect(request.app.state.db_path) as conn:
            a = conn.execute("SELECT params_json FROM parameter_versions WHERE id=?", (left,)).fetchone()
            b = conn.execute("SELECT params_json FROM parameter_versions WHERE id=?", (right,)).fetchone()
        if not a or not b:
            raise HTTPException(404, detail="参数版本不存在")
        aa, bb = json.loads(a["params_json"]), json.loads(b["params_json"])
        return {"left": left, "right": right, "differences": [
          {"parameter": k, "left": aa[k], "right": bb[k], "delta": bb[k] - aa[k]}
          for k in aa if aa[k] != bb[k]]}

    @router.post("/forecasts")
    def forecast(request: Request, body: ForecastInput, x_operator: str = Depends(WRITE)):
        error = None
        with connect(request.app.state.db_path, write=True) as conn:
            conn.execute('SAVEPOINT manual_run')
            try:
                result = service.run_forecast(conn, body.dataset_id, body.parameter_version_id, x_operator)
                conn.execute('RELEASE manual_run')
            except (ValueError, TypeError, ArithmeticError) as exc:
                conn.execute('ROLLBACK TO manual_run')
                conn.execute('RELEASE manual_run')
                log(conn, x_operator, 'forecast_error', 'dataset', body.dataset_id,
                    {'parameter_version_id':body.parameter_version_id,'error':str(exc)[:200]})
                error = exc
        if error is not None:
            raise fail(error)
        return result

    @router.get("/forecasts")
    def list_forecasts(request: Request, event: str | None = None, status: str | None = None,
                       limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
        with connect(request.app.state.db_path) as conn:
            ids = [r[0] for r in conn.execute("""SELECT r.id FROM forecast_runs r JOIN datasets d ON d.id=r.dataset_id
                WHERE (? IS NULL OR d.event_name=?) AND (? IS NULL OR r.status=?)
                ORDER BY r.id DESC LIMIT ? OFFSET ?""", (event,event,status,status,limit,offset))]
            return [service.get_run(conn, i, include_points=False) for i in ids]

    @router.get("/forecasts/{run_id}")
    def detail(request: Request, run_id: int):
        with connect(request.app.state.db_path) as conn:
            try:
                return service.get_run(conn, run_id)
            except ValueError as exc:
                raise HTTPException(404, detail=str(exc))

    @router.post('/forecasts/{run_id}/submit')
    def submit(request: Request, run_id: int, body: SignInput, operator: str = Depends(WRITE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.submit_forecast(conn, run_id, operator, body.note)
            except ValueError as exc:
                raise fail(exc)

    @router.post('/forecasts/{run_id}/reject')
    def reject(request: Request, run_id: int, body: SignInput, operator: str = Depends(REVIEW)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.reject_forecast(conn, run_id, operator, body.note)
            except ValueError as exc:
                raise fail(exc)

    @router.get('/forecasts/{run_id}/snapshot')
    def snapshot(request: Request, run_id: int):
        with connect(request.app.state.db_path) as conn:
            try:
                return service.snapshot(conn, run_id)
            except ValueError as exc:
                raise HTTPException(404, str(exc))

    @router.get('/forecasts/{run_id}/product')
    def product(request: Request, run_id: int, format: str = Query('json', pattern='^(json|csv)$')):
        with connect(request.app.state.db_path) as conn:
            try:
                result = service.get_run(conn, run_id)
            except ValueError as exc:
                raise HTTPException(404, str(exc))
            if result['status'] != 'issued':
                raise HTTPException(409, '只有已签发的预报可以导出产品')
        # JSON contains the entire issued record, version identifiers and time series.
        if format == 'json':
            data = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
            return Response(data, media_type='application/json', headers={'Content-Disposition': f'attachment; filename="forecast-{run_id}.json"'})
        buf = io.StringIO()
        fields = ['time_label','rainfall','evaporation','observed','simulated']
        writer = csv.writer(buf)
        writer.writerow(['run_id','event','data_version','parameter_version_id','signed_at','signer']+fields)
        for point in result['points']:
            # Prefix potentially formula-like external event labels to keep CSV safe in spreadsheets.
            event = result['event_name']
            if event.startswith(('=', '+', '-', '@')):
                event = "'" + event
            writer.writerow([run_id,event,result['data_version'],result['parameter_version_id'],result['signed_at'],result['signer']]+[point[f] for f in fields])
        return Response(buf.getvalue().encode('utf-8-sig'), media_type='text/csv', headers={'Content-Disposition': f'attachment; filename="forecast-{run_id}.csv"'})

    @router.get("/forecasts/{run_id}/errors", tags=["historical review"], responses={200:{"content":{"text/csv":{}}}})
    def errors(request: Request, run_id: int):
        """Export analysis, not a signed forecast product."""
        with connect(request.app.state.db_path) as conn:
            try:
                result = service.get_run(conn,run_id)
            except ValueError as exc:
                raise HTTPException(404,str(exc))
        buf=io.StringIO()
        writer=csv.writer(buf)
        writer.writerow(["run_id","data_version","parameter_version_id","time_label","observed_m3s","simulated_m3s","error_m3s","absolute_error_m3s","squared_error_m6s2"])
        for point in result["points"]:
            error=point["simulated"]-point["observed"]
            writer.writerow([run_id,result["data_version"],result["parameter_version_id"],point["time_label"],point["observed"],point["simulated"],error,abs(error),error**2])
        return Response(buf.getvalue().encode("utf-8-sig"),media_type="text/csv",headers={"Content-Disposition":f'attachment; filename="forecast-{run_id}-errors.csv"'})

    @router.post("/forecasts/{run_id}/sign")
    def sign(request: Request, run_id: int, body: SignInput, x_operator: str = Depends(REVIEW)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.sign_forecast(conn, run_id, x_operator, body.note)
            except ValueError as exc:
                raise fail(exc)

    @router.post("/forecasts/{run_id}/replay")
    def replay(request: Request, run_id: int, user=Depends(authenticated)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.replay_forecast(conn, run_id, user["username"])
            except ValueError as exc:
                raise fail(exc)

    @router.get("/audit")
    def audit(request: Request):
        with connect(request.app.state.db_path) as conn:
            rows = [dict(x) for x in conn.execute("SELECT * FROM audit_events ORDER BY id DESC LIMIT 100")]
        for row in rows:
            row["detail"] = json.loads(row.pop("detail_json"))
        return rows

    @router.get("/schedules")
    def schedules(request: Request):
        with connect(request.app.state.db_path) as conn:
            return [dict(x) for x in conn.execute("SELECT * FROM schedules ORDER BY id DESC")]

    @router.post("/schedules")
    def schedule(request: Request, body: ScheduleInput, x_operator: str = Depends(WRITE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return service.create_schedule(conn, body.dataset_id, body.parameter_version_id, body.interval_minutes, x_operator)
            except ValueError as exc:
                raise fail(exc)

    @router.post("/schedules/{schedule_id}/enabled")
    def schedule_toggle(request: Request, schedule_id: int, body: ToggleInput,
                        x_operator: str = Depends(WRITE)):
        with connect(request.app.state.db_path, write=True) as conn:
            if not conn.execute("SELECT id FROM schedules WHERE id=?", (schedule_id,)).fetchone():
                raise HTTPException(404, detail="定时任务不存在")
            if body.enabled:
                archived = conn.execute('SELECT p.archived_at FROM schedules s JOIN parameter_versions p ON s.parameter_version_id=p.id WHERE s.id=?',(schedule_id,)).fetchone()
                if archived and archived['archived_at']:
                    raise HTTPException(400, '定时任务关联的方案已归档，请新建任务')
            conn.execute("UPDATE schedules SET enabled=? WHERE id=?", (int(body.enabled), schedule_id))
            service.log(conn, x_operator, "schedule_toggle", "schedule", schedule_id, {"enabled": body.enabled})
        return {"schedule_id": schedule_id, "enabled": body.enabled}

    @router.get('/warning-rules', tags=['warnings'])
    def rules(request: Request):
        with connect(request.app.state.db_path) as conn:
            return extensions.current_rule(conn)

    @router.post('/warning-rules', tags=['warnings'])
    def new_rule(request: Request, body: WarningRuleInput, operator: str = Depends(MANAGE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return extensions.create_rule(conn, body.watch, body.severe, operator)
            except ValueError as exc:
                raise fail(exc)

    @router.get('/warnings', tags=['warnings'])
    def warning_list(request: Request, unread_only: bool = False,
                     limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0), user=Depends(authenticated)):
        with connect(request.app.state.db_path) as conn:
            return extensions.warnings(conn, user['username'], unread_only, limit, offset)

    @router.get('/forecasts/{run_id}/warning', tags=['warnings'])
    def forecast_warning(request: Request, run_id: int):
        with connect(request.app.state.db_path) as conn:
            try:
                return {'run_id':run_id,'evaluation':extensions.warning_for_run(conn,run_id)}
            except ValueError as exc:
                raise HTTPException(404,str(exc))

    @router.post('/warnings/{run_id}/read', tags=['warnings'])
    def warning_read(request: Request, run_id: int, user=Depends(authenticated)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return extensions.mark_read(conn,run_id,user['username'])
            except ValueError as exc:
                raise fail(exc)

    @router.get('/ensembles', tags=['ensembles'])
    def ensemble_list(request: Request, limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
        with connect(request.app.state.db_path) as conn:
            rows=conn.execute('''SELECT e.id,e.run_id,e.created_at,e.operator,e.spec_json,d.event_name
                                  FROM ensembles e JOIN forecast_runs f ON f.id=e.run_id
                                  JOIN datasets d ON d.id=f.dataset_id ORDER BY e.id DESC LIMIT ? OFFSET ?''',(limit,offset))
            items=[dict(r) for r in rows]
            for item in items:
                item['spec']=json.loads(item.pop('spec_json'))
            return items

    @router.post('/forecasts/{run_id}/ensembles', tags=['ensembles'])
    def ensemble_create(request: Request, run_id: int, body: EnsembleInput, operator: str = Depends(WRITE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return extensions.create_ensemble(conn,run_id,body.model_dump(),operator)
            except ValueError as exc:
                raise fail(exc)

    @router.get('/ensembles/{ensemble_id}', tags=['ensembles'])
    def ensemble_detail(request: Request, ensemble_id: int):
        with connect(request.app.state.db_path) as conn:
            try:
                return extensions.get_ensemble(conn,ensemble_id)
            except ValueError as exc:
                raise HTTPException(404,str(exc))

    @router.post('/ensembles/{ensemble_id}/replay', tags=['ensembles'])
    def ensemble_replay(request: Request, ensemble_id: int, user=Depends(authenticated)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return extensions.replay_ensemble(conn,ensemble_id,user['username'])
            except ValueError as exc:
                raise fail(exc)

    @router.get('/corrections', tags=['corrections'])
    def correction_list(request: Request, limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
        with connect(request.app.state.db_path) as conn:
            rows=conn.execute("""SELECT c.id,c.run_id,c.parent_id,c.operator,c.created_at,c.spec_json,d.event_name
                FROM corrections c JOIN forecast_runs f ON f.id=c.run_id JOIN datasets d ON d.id=f.dataset_id
                ORDER BY c.id DESC LIMIT ? OFFSET ?""", (limit,offset))
            items=[]
            for row in rows:
                item=dict(row); spec=json.loads(item.pop('spec_json'))
                item.update(gain=spec['gain'], observed_steps=len(spec['observations']))
                items.append(item)
            return items

    @router.post('/forecasts/{run_id}/corrections', tags=['corrections'])
    def correction_create(request: Request, run_id: int, body: CorrectionInput, operator: str = Depends(WRITE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return correction.create(conn,run_id,body.observed_steps,body.gain,operator)
            except ValueError as exc:
                raise fail(exc)

    @router.get('/corrections/{correction_id}', tags=['corrections'])
    def correction_detail(request: Request, correction_id: int):
        with connect(request.app.state.db_path) as conn:
            try:
                return correction.get_correction(conn,correction_id)
            except ValueError as exc:
                raise HTTPException(404,str(exc))

    @router.post('/corrections/{correction_id}/advance', tags=['corrections'])
    def correction_advance(request: Request, correction_id: int, body: ObservationInput, operator: str = Depends(WRITE)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return correction.advance(conn,correction_id,body.seq,body.observed,operator)
            except ValueError as exc:
                raise fail(exc)

    @router.post('/corrections/{correction_id}/replay', tags=['corrections'])
    def correction_replay(request: Request, correction_id: int, user=Depends(authenticated)):
        with connect(request.app.state.db_path, write=True) as conn:
            try:
                return correction.replay(conn,correction_id,user['username'])
            except ValueError as exc:
                raise fail(exc)

    @router.get("/model-versions",tags=["model releases"])
    def model_versions(request:Request):
        with connect(request.app.state.db_path) as conn:
            return [dict(x) for x in conn.execute("SELECT * FROM model_versions ORDER BY id")]

    @router.post("/model-versions",tags=["model releases"])
    def register_model(request:Request,body:ModelReleaseInput,operator:str=Depends(MANAGE)):
        with connect(request.app.state.db_path,write=True) as conn:
            try: return releases.register(conn,body.name,body.parameter_version_id,operator)
            except ValueError as exc: raise fail(exc)

    @router.get("/model-rollout",tags=["model releases"])
    def model_rollout(request:Request):
        with connect(request.app.state.db_path) as conn:
            return releases.rollout(conn)

    @router.put("/model-rollout",tags=["model releases"])
    def set_model_rollout(request:Request,body:RolloutInput,operator:str=Depends(MANAGE)):
        with connect(request.app.state.db_path,write=True) as conn:
            try: return releases.configure(conn,body.stable_id,body.candidate_id,body.percent,operator)
            except ValueError as exc: raise fail(exc)

    @router.get("/quality/inspections",tags=["quality inspection"])
    def quality_inspections(request:Request,limit:int=Query(50,ge=1,le=200),operator:str=Depends(REVIEW)):
        with connect(request.app.state.db_path) as conn:
            return [dict(x) for x in conn.execute("SELECT * FROM quality_inspections ORDER BY id DESC LIMIT ?",(limit,))]

    @router.get("/quality/alerts",tags=["quality inspection"])
    def quality_alerts(request:Request,limit:int=Query(100,ge=1,le=200),operator:str=Depends(REVIEW)):
        with connect(request.app.state.db_path) as conn:
            return [dict(x) for x in conn.execute("SELECT * FROM quality_alerts ORDER BY id DESC LIMIT ?",(limit,))]

    @router.post("/quality/inspect",tags=["quality inspection"])
    def quality_inspect(request:Request,operator:str=Depends(MANAGE)):
        with connect(request.app.state.db_path,write=True) as conn:
            return inspection.inspect(conn,True,operator)

    @router.post("/quality/alerts/{alert_id}/ack",tags=["quality inspection"])
    def quality_ack(request:Request,alert_id:int,operator:str=Depends(REVIEW)):
        from .store import utc_now
        with connect(request.app.state.db_path,write=True) as conn:
            row=conn.execute("SELECT * FROM quality_alerts WHERE id=?",(alert_id,)).fetchone()
            if not row: raise HTTPException(404,"质量告警不存在")
            if not row["acknowledged_at"]:
                conn.execute("UPDATE quality_alerts SET acknowledged_at=?,acknowledged_by=? WHERE id=?",(utc_now(),operator,alert_id))
                log(conn,operator,"quality_ack","quality_alert",alert_id)
            return dict(conn.execute("SELECT * FROM quality_alerts WHERE id=?",(alert_id,)).fetchone())

    @router.get("/quality/report",tags=["quality inspection"])
    def quality_report(request:Request,date:str=Query(pattern=r"^\d{4}-\d{2}-\d{2}$"),operator:str=Depends(REVIEW)):
        with connect(request.app.state.db_path) as conn:
            scans=conn.execute("SELECT COUNT(*),COALESCE(SUM(scanned),0),COALESCE(MAX(duration_ms),0) FROM quality_inspections WHERE substr(started_at,1,10)=?",(date,)).fetchone()
            alerts=conn.execute("SELECT COUNT(*),COALESCE(SUM(acknowledged_at IS NULL),0) FROM quality_alerts WHERE substr(created_at,1,10)=?",(date,)).fetchone()
            errors=conn.execute("SELECT COUNT(*) FROM audit_events WHERE action='forecast_error' AND substr(timestamp,1,10)=?",(date,)).fetchone()[0]
            return {"date_utc":date,"inspections":scans[0],"scanned":scans[1],"max_duration_ms":scans[2],"alerts":alerts[0],"unacknowledged":alerts[1],"forecast_errors":errors,"arrival":inspection.arrival_report(conn,date)}

    @router.get("/notifications",tags=["notifications"])
    def notification_status(request:Request,limit:int=Query(100,ge=1,le=200),operator:str=Depends(REVIEW)):
        with connect(request.app.state.db_path) as conn:
            return notifications.public_rows(conn,limit)

    app.include_router(router)
    return app


app = create_app()
