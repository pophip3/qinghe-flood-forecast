"""UC1—UC5 系统接口验收；所有测试使用临时 SQLite 数据库。"""
import io
from pathlib import Path
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from app.config import ROOT
from app.auth import DEMO_PASSWORDS
from app.main import create_app
from app.store import connect
from app.service import process_due_schedules


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "data.sqlite3", scheduler=False)) as c:
        c.headers.update(auth_headers(c, "admin"))
        yield c


def auth_headers(client, role):
    r = client.post("/api/auth/login", json={"username": role, "password": DEMO_PASSWORDS[role]})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def sample_csv():
    return (ROOT / "events" / "event1.csv").read_bytes()


def dataset_by_event(client, event):
    return next(d for d in client.get("/api/datasets").json() if d["event_name"] == event)


def upload(client, data, event="event1"):
    return client.post("/api/datasets/import", data={"event_name": event},
                       files={"file": ("new.csv", data, "text/csv")}).json()


def test_seed_and_health(client):
    assert client.get("/health").json()["status"] == "ok"
    d = client.get("/api/datasets").json()
    assert len(d) == 4
    assert {x["event_name"] for x in d} == {"event1", "event2", "event3", "event4"}
    assert len(client.get("/api/parameters").json()[0]["params"]) == 16


def test_qc_valid_import_creates_immutable_version(client):
    original = dataset_by_event(client,"event1")
    result = upload(client, sample_csv())
    assert result["status"] == "accepted"
    assert result["version"] == original["version"] + 1
    assert client.get("/api/datasets").json()[0]["id"] == result["dataset_id"]
    assert len(client.get(f"/api/datasets/{result['dataset_id']}/rows").json()["rows"]) == 40


def test_qc_rejects_missing_and_negative_and_preserves_issue(client):
    df = pd.read_csv(io.BytesIO(sample_csv()))
    df.loc[3, "P_青岭(mm)"] = -999
    df.loc[5, "蒸发皿EM(mm)"] = -3
    result = upload(client, df.to_csv(index=False).encode("utf-8-sig"))
    assert result["status"] == "rejected" and result["dataset_id"] is None
    assert result["issue_count"] >= 2
    rows = client.get("/api/ingestions").json()
    assert rows[0]["status"] == "rejected"
    assert any(x["code"] == "negative" for x in rows[0]["issues"])
    assert any(x["code"] == "missing_mark" for x in rows[0]["issues"])


def test_qc_rejects_time_disorder_and_area_rain(client):
    df = pd.read_csv(io.BytesIO(sample_csv()))
    df.loc[4, "时间"] = df.loc[2, "时间"]
    df.loc[7, "面雨量P(mm)"] = 30
    result = upload(client, df.to_csv(index=False).encode("utf-8-sig"))
    codes = {x["code"] for x in result["issues"]}
    assert {"interval", "thiessen"} <= codes
    assert result["status"] == "rejected"


def test_unknown_event_requires_explicit_initial_state(client):
    result = upload(client, sample_csv(), event="unlisted")
    assert result["status"] == "rejected"
    assert "initial_state" in {x["code"] for x in result["issues"]}


def test_phase1_baseline_forecast_and_issuance(client):
    event = dataset_by_event(client, "event4")
    created = client.post("/api/forecasts", json={"dataset_id": event["id"]})
    assert created.status_code == 200
    result = created.json()
    assert abs(result["metrics"]["DC"] - 0.998976) < 2e-6
    assert abs(result["metrics"]["RMSE(m³/s)"] - 3.642) < 0.003
    assert result["balance"]["水量检验"].startswith("通过")
    detail = client.get(f"/api/forecasts/{result['id']}").json()
    assert len(detail["points"]) == 40
    assert detail["points"][0]["time_label"] == "2023-08-27 00:00"
    assert client.post(f"/api/forecasts/{result['id']}/submit", json={}).status_code == 200
    reviewer = auth_headers(client, "reviewer")
    issued = client.post(f"/api/forecasts/{result['id']}/sign", json={"note": "课程演示签发"}, headers=reviewer)
    assert issued.status_code == 200
    assert issued.json()["status"] == "issued"
    assert issued.json()["signed_at"] is not None
    assert client.post(f"/api/forecasts/{result['id']}/sign", json={}, headers=reviewer).status_code == 400


def test_replay_same_after_new_data_and_new_parameters(client):
    event = dataset_by_event(client, "event1")
    result = client.post("/api/forecasts", json={"dataset_id": event["id"]}).json()
    assert upload(client, sample_csv())["status"] == "accepted"
    base = client.get("/api/parameters").json()[0]
    new = client.post("/api/parameters", json={"scenario":"新版本","base_id":base["id"],"changes":{"X":0.17},"activate":True})
    assert new.status_code == 200
    check = client.post(f"/api/forecasts/{result['id']}/replay").json()
    assert check["passed"] is True
    assert check["max_abs_error_m3s"] == 0
    assert client.get(f"/api/forecasts/{result['id']}").json()["parameter_version_id"] == base["id"]


def test_parameters_activate_compare_and_reject_invalid(client):
    base = client.get("/api/parameters").json()[0]
    wrong = client.post("/api/parameters", json={"scenario":"非法", "changes":{"X":0.45}})
    assert wrong.status_code == 400
    version = client.post("/api/parameters", json={"scenario":"试验", "base_id":base["id"],"changes":{"X":0.17}}).json()
    assert version["version"] == 1
    cmp = client.get(f"/api/parameters/compare/{base['id']}/{version['id']}").json()
    assert len(cmp["differences"]) == 1 and cmp["differences"][0]["parameter"] == "X"
    assert client.post(f"/api/parameters/{version['id']}/activate").status_code == 200
    params = client.get("/api/parameters").json()
    assert sum(x["is_active"] for x in params) == 1
    assert next(x for x in params if x["is_active"])["id"] == version["id"]


def test_schedule_executes_when_due(client):
    event = dataset_by_event(client, "event2")
    created = client.post("/api/schedules", json={"dataset_id":event["id"],"interval_minutes":60})
    assert created.status_code == 200
    sid = created.json()["id"]
    with connect(client.app.state.db_path) as db:
        db.execute("UPDATE schedules SET next_run_utc='2000-01-01T00:00:00+00:00' WHERE id=?", (sid,))
        runs = process_due_schedules(db)
    assert len(runs) == 1
    result = client.get(f"/api/forecasts/{runs[0]}").json()
    assert result["triggered_by"] == "schedule"
    assert client.post(f"/api/schedules/{sid}/enabled", json={"enabled":False}).json()["enabled"] is False


def test_operations_are_audited(client):
    event = dataset_by_event(client, "event1")
    run = client.post("/api/forecasts", json={"dataset_id":event["id"]}, headers={"X-Operator":"student-reviewer"}).json()
    client.post(f"/api/forecasts/{run['id']}/replay")
    client.post(f"/api/forecasts/{run['id']}/submit", json={})
    client.post(f"/api/forecasts/{run['id']}/sign",json={"note":"签发"}, headers=auth_headers(client,"reviewer"))
    audit = client.get("/api/audit").json()
    actions = {x["action"] for x in audit}
    assert {"data_import","forecast_create","forecast_replay","forecast_issue"} <= actions
    assert not any(x["operator"] == "student-reviewer" for x in audit)
    assert any(x["operator"] == "admin" and x["action"] == "forecast_create" for x in audit)


def test_auto_openapi_and_offline_home(client):
    r=client.get('/');assert r.status_code==200 and '青河流域洪水预报系统' in r.text
    assert client.get('/assets/style.css').status_code==200
    assert client.get('/assets/site.js').status_code==200
    paths=client.get('/openapi.json').json()['paths']
    assert all(path in paths for path in ('/api/datasets/import','/api/forecasts','/api/forecasts/{run_id}/sign','/api/audit'))


def test_golden_regression_all_four_events(client):
    import json
    expected = json.loads((ROOT / "golden" / "expected_metrics.json").read_text(encoding="utf-8"))
    for event, reference in expected.items():
        dataset = dataset_by_event(client, event)
        result = client.post("/api/forecasts", json={"dataset_id": dataset["id"]}).json()
        assert abs(result["metrics"]["DC"] - reference["DC"]) < 1e-8
        assert abs(result["metrics"]["RMSE(m³/s)"] - reference["RMSE(m3/s)"]) < 1e-6
        assert result["balance"]["全链路最大时段残差(mm)"] < 1e-7
        assert len(client.get(f"/api/forecasts/{result['id']}").json()["points"]) == reference["periods"]


def test_login_required_bad_password_and_logout(client):
    assert client.get('/api/datasets',headers={'Authorization':''}).status_code == 401
    assert client.post('/api/auth/login',json={'username':'admin','password':'incorrect'}).status_code == 401
    token = auth_headers(client,'viewer')
    assert client.get('/api/auth/me',headers=token).json()['role'] == 'viewer'
    assert client.post('/api/auth/logout',headers=token).status_code == 200
    assert client.get('/api/datasets',headers=token).status_code == 401


def test_roles_enforced_on_server(client):
    event = dataset_by_event(client,'event4')
    view = auth_headers(client,'viewer')
    forecaster = auth_headers(client,'forecaster')
    reviewer = auth_headers(client,'reviewer')
    assert client.get('/api/datasets',headers=view).status_code == 200
    assert client.post('/api/forecasts',json={'dataset_id':event['id']},headers=view).status_code == 403
    assert client.post('/api/parameters',json={'scenario':'illegal'},headers=forecaster).status_code == 403
    assert client.post('/api/forecasts',json={'dataset_id':event['id']},headers=reviewer).status_code == 403
    result = client.post('/api/forecasts',json={'dataset_id':event['id']},headers={**forecaster,'X-Operator':'admin'}).json()
    assert result['operator'] == 'forecaster'
    assert client.post(f"/api/forecasts/{result['id']}/sign",json={},headers=forecaster).status_code == 403


def test_expired_token(client):
    token = auth_headers(client,'viewer')
    with connect(client.app.state.db_path,write=True) as conn:
        conn.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00+00:00' WHERE username='viewer'")
    assert client.get('/api/datasets',headers=token).status_code == 401


def test_review_reject_resubmit_and_product_export(client):
    event = dataset_by_event(client,'event4')
    reviewer = auth_headers(client,'reviewer')
    run = client.post('/api/forecasts',json={'dataset_id':event['id']}).json()
    url = f"/api/forecasts/{run['id']}"
    assert client.get(url+'/product').status_code == 409
    assert client.post(url+'/sign',json={},headers=reviewer).status_code == 400
    assert client.post(url+'/submit',json={}).json()['status'] == 'pending'
    assert client.post(url+'/sign',json={}).status_code == 400
    assert client.post(url+'/reject',json={},headers=reviewer).status_code == 400
    assert client.post(url+'/reject',json={'note':'请复核'},headers=reviewer).json()['status'] == 'rejected'
    assert client.post(url+'/submit',json={'note':'已复核'}).json()['status'] == 'pending'
    assert client.post(url+'/sign',json={'note':'审核通过'},headers=reviewer).json()['signer'] == 'reviewer'
    assert client.post(url+'/submit',json={}).status_code == 400
    product = client.get(url+'/product').json()
    assert product['status'] == 'issued' and len(product['points']) == 40 and len(product['reviews']) == 4
    csv_file = client.get(url+'/product?format=csv')
    assert csv_file.status_code == 200
    assert len(pd.read_csv(io.BytesIO(csv_file.content))) == 40
    assert client.get('/api/forecasts',params={'event':'event4','status':'issued'}).json()[0]['id'] == run['id']


def test_archive_keeps_history_and_blocks_new_run(client):
    event = dataset_by_event(client,'event1')
    base = client.get('/api/parameters').json()[0]['id']
    assert client.delete(f'/api/parameters/{base}').status_code == 400
    ver = client.post('/api/parameters',json={'scenario':'临时方案','changes':{'X':0.17}}).json()['id']
    run = client.post('/api/forecasts',json={'dataset_id':event['id'],'parameter_version_id':ver}).json()['id']
    assert client.delete(f'/api/parameters/{ver}').json()['archived']
    assert client.post('/api/forecasts',json={'dataset_id':event['id'],'parameter_version_id':ver}).status_code == 400
    assert client.post(f'/api/parameters/{ver}/activate').status_code == 400
    assert client.get(f'/api/forecasts/{run}').json()['parameter_version_id'] == ver
    assert client.post(f'/api/forecasts/{run}/replay',json={}).json()['passed'] is True


def test_schedule_freezes_version_and_archive_guard(client):
    event = dataset_by_event(client,'event2')
    base = client.get('/api/parameters').json()[0]['id']
    schedule = client.post('/api/schedules',json={'dataset_id':event['id'],'interval_minutes':1}).json()
    assert schedule['parameter_version_id'] == base
    new = client.post('/api/parameters',json={'scenario':'新生效方案','changes':{'X':0.17},'activate':True}).json()['id']
    assert client.delete(f'/api/parameters/{base}').status_code == 400
    with connect(client.app.state.db_path,write=True) as db:
        db.execute("UPDATE schedules SET next_run_utc='2000-01-01T00:00:00+00:00'")
        runs = process_due_schedules(db)
    assert client.get(f'/api/forecasts/{runs[0]}').json()['parameter_version_id'] == base
    assert client.post(f"/api/schedules/{schedule['id']}/enabled",json={'enabled':False}).status_code == 200
    assert client.delete(f'/api/parameters/{base}').status_code == 200
    assert client.post(f"/api/schedules/{schedule['id']}/enabled",json={'enabled':True}).status_code == 400


def test_snapshot_integrity_and_corruption_detection(client):
    event = dataset_by_event(client,'event4')
    run = client.post('/api/forecasts',json={'dataset_id':event['id']}).json()['id']
    url = f'/api/forecasts/{run}'
    snap = client.get(url+'/snapshot').json()
    assert len(snap['params']) == 16 and len(snap['initial_state']) == 7
    assert all(len(h)==64 for h in snap['hashes'].values())
    assert all(client.post(url+'/replay',json={}).json()['checks'].values())
    with connect(client.app.state.db_path,write=True) as conn:
        conn.execute('UPDATE forecast_points SET simulated=simulated+1 WHERE run_id=? AND seq=0',(run,))
    assert client.post(url+'/replay',json={}).json()['passed'] is False
    assert client.post(url+'/submit',json={}).status_code == 200
    assert client.post(url+'/sign',json={},headers=auth_headers(client,'reviewer')).status_code == 400


def test_qc_rejected_raw_file_can_be_retrieved(client):
    data = (ROOT/'tests/data/event1_缺测.csv').read_bytes()
    out = upload(client,data)
    assert out['status']=='rejected'
    assert client.get(f"/api/ingestions/{out['ingestion_id']}/raw").content == data
    assert client.get('/api/ingestions').json()[0]['has_raw'] == 1


def test_invalid_initial_state_and_incompatible_capacity(client):
    csv_bytes=sample_csv()
    r=client.post('/api/datasets/import',data={'event_name':'new','initial_state_json':'[]'},files={'file':('new.csv',csv_bytes)})
    assert r.json()['status']=='rejected'
    state={'WU':100,'WL':10,'WD':0,'S':25,'QS':0.5,'QI':3,'QG':6}
    import json
    r=client.post('/api/datasets/import',data={'event_name':'new','initial_state_json':json.dumps(state)},files={'file':('new.csv',csv_bytes)})
    did=r.json()['dataset_id']
    assert client.post('/api/forecasts',json={'dataset_id':did}).status_code==400
    assert client.get('/api/audit').json()[0]['action']=='forecast_error'


def test_restart_persists_runs_and_schema(client):
    event=dataset_by_event(client,'event1')
    result=client.post('/api/forecasts',json={'dataset_id':event['id']}).json()
    with TestClient(create_app(client.app.state.db_path,scheduler=False)) as other:
        other.headers.update(auth_headers(other,'viewer'))
        assert other.get(f"/api/forecasts/{result['id']}").json()['metrics']==result['metrics']
        assert len(other.get('/api/datasets').json())==4
