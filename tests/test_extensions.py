"""O2/O3 regression tests using independent temporary databases."""
import json
import numpy as np
from fastapi.testclient import TestClient
from app.main import create_app
from app.store import connect
from app.service import process_due_schedules
from test_phase2_api import auth_headers, dataset_by_event
import pytest


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / 'extensions.sqlite3', scheduler=False)) as c:
        c.headers.update(auth_headers(c,'admin'))
        yield c


def run(client, event='event4'):
    response=client.post('/api/forecasts',json={'dataset_id':dataset_by_event(client,event)['id']})
    assert response.status_code==200, response.text
    return response.json()


def ensemble(client,run_id,**options):
    response=client.post(f'/api/forecasts/{run_id}/ensembles',json=options)
    assert response.status_code==200,response.text
    return response.json()


def test_warning_levels_and_time(client):
    small=run(client,'event1'); large=run(client,'event2'); medium=run(client,'event4')
    inbox=client.get('/api/warnings').json()
    items={x['run_id']:x for x in inbox['items']}
    assert small['id'] not in items
    assert items[large['id']]['level']=='severe'
    item=items[medium['id']]
    assert item['level']=='watch' and item['peak']>=400
    detail=client.get(f"/api/forecasts/{medium['id']}").json()['points']
    assert item['peak']==max(x['simulated'] for x in detail)
    assert item['first_exceedance']==next(x['time_label'] for x in detail if x['simulated']>=400)


def test_warning_threshold_version_immutable(client):
    old=run(client)
    assert client.post('/api/warning-rules',json={'watch':900,'severe':800}).status_code==400
    assert client.post('/api/warning-rules',json={'watch':500,'severe':1000}).status_code==200
    new=run(client)
    inbox=client.get('/api/warnings').json()['items']
    assert not any(x['run_id']==new['id'] for x in inbox)
    record=next(x for x in inbox if x['run_id']==old['id'])
    assert record['watch']==400 and record['rule_id']==1


def test_warning_read_state_is_per_user_and_idempotent(client):
    r=run(client); path=f"/api/warnings/{r['id']}/read"
    reviewer=auth_headers(client,'reviewer')
    assert client.get('/api/warnings',headers=reviewer).json()['unread_count']==1
    for _ in range(2): assert client.post(path,json={}).status_code==200
    assert client.get('/api/warnings?unread_only=true').json()['items']==[]
    assert client.get('/api/warnings',headers=reviewer).json()['unread_count']==1
    events=client.get('/api/audit').json()
    assert sum(x['action']=='warning_read' for x in events)==1
    assert client.post('/api/warnings/99999/read',json={}).status_code==400


def test_schedule_generates_warning(client):
    d=dataset_by_event(client,'event4')
    assert client.post('/api/schedules',json={'dataset_id':d['id'],'interval_minutes':1}).status_code==200
    with connect(client.app.state.db_path,write=True) as db:
        db.execute("UPDATE schedules SET next_run_utc='2000-01-01T00:00:00+00:00'")
        ids=process_due_schedules(db)
    assert len(ids)==1 and client.get('/api/warnings').json()['items'][0]['run_id']==ids[0]


def test_ensemble_quantiles_and_conservation(client):
    r=run(client); record=ensemble(client,r['id'],members=20,spread=.2,seed=47); z=record['result']
    assert len(z['member_flows'])==20 and all(len(x)==40 for x in z['member_flows'])
    assert all(.8<=v<=1.2 for v in z['factors'])
    assert np.allclose(np.quantile(z['member_flows'],[.05,.5,.95],axis=0),[z['p05'],z['p50'],z['p95']])
    assert np.all(np.array(z['p05'])<=z['p50']) and np.all(np.array(z['p50'])<=z['p95'])
    assert z['max_balance_residual_mm']<1e-7
    detail=client.get(f"/api/forecasts/{r['id']}").json()
    assert z['baseline']==[x['simulated'] for x in detail['points']]
    assert detail['metrics']==r['metrics'] and detail['status']=='completed'


def test_ensemble_seed_replay_and_immutable_snapshot(client):
    r=run(client); a=ensemble(client,r['id'],members=5,seed=7); b=ensemble(client,r['id'],members=5,seed=7)
    assert a['result_sha256']==b['result_sha256']
    assert a['result_sha256']!=ensemble(client,r['id'],members=5,seed=8)['result_sha256']
    p=client.post('/api/parameters',json={'scenario':'switch','changes':{'X':.17},'activate':True})
    assert p.status_code==200
    assert client.post(f"/api/ensembles/{a['id']}/replay",json={}).json()['passed']
    assert len(client.get('/api/ensembles').json())==3


def test_ensemble_tamper_detected(client):
    r=run(client); a=ensemble(client,r['id'],members=5)
    with connect(client.app.state.db_path,write=True) as db:
        z=a['result'];z['p50'][0]+=1
        db.execute('UPDATE ensembles SET result_json=? WHERE id=?',(json.dumps(z),a['id']))
    assert not client.post(f"/api/ensembles/{a['id']}/replay",json={}).json()['passed']


def test_ensemble_reject_invalid_and_role(client):
    r=run(client); url=f"/api/forecasts/{r['id']}/ensembles"
    viewer=auth_headers(client,'viewer')
    assert client.post(url,json={},headers=viewer).status_code==403
    assert client.post('/api/warning-rules',json={'watch':200,'severe':400},headers=viewer).status_code==403
    assert client.post(url,json={'members':51}).status_code==422
    assert client.post(url,json={'spread':0}).status_code==422
    assert client.post('/api/forecasts/99999/ensembles',json={}).status_code==400
    assert client.get('/api/ensembles/99999').status_code==404
    assert client.get('/api/warnings',headers={'Authorization':''}).status_code==401


def test_warning_evaluation_includes_no_exceedance_and_equal_threshold(client):
    r=run(client,'event1'); endpoint=f"/api/forecasts/{r['id']}/warning"
    item=client.get(endpoint).json()['evaluation']
    assert item['level']=='none' and item['first_exceedance'] is None
    peak=item['peak']
    assert client.post('/api/warning-rules',json={'watch':peak,'severe':peak+100}).status_code==200
    r2=run(client,'event1')
    assert client.get(f"/api/forecasts/{r2['id']}/warning").json()['evaluation']['level']=='watch'
    assert client.get(endpoint).json()['evaluation']['rule_id']==1


def test_ensemble_rejects_tampered_source(client):
    r=run(client); a=ensemble(client,r['id'],members=5)
    with connect(client.app.state.db_path,write=True) as db:
        db.execute("UPDATE forecast_runs SET params_snapshot='{}' WHERE id=?",(r['id'],))
    assert client.post(f"/api/forecasts/{r['id']}/ensembles",json={}).status_code==400
    assert not client.post(f"/api/ensembles/{a['id']}/replay",json={}).json()['passed']


def test_extensions_persist_across_restart(tmp_path):
    path=tmp_path/'persist.sqlite3'
    with TestClient(create_app(path,scheduler=False)) as c:
        c.headers.update(auth_headers(c,'admin'))
        r=run(c); e=ensemble(c,r['id'],members=5)
        c.post(f"/api/warnings/{r['id']}/read",json={})
    with TestClient(create_app(path,scheduler=False)) as c:
        c.headers.update(auth_headers(c,'admin'))
        assert c.get('/api/warnings').json()['unread_count']==0
        assert c.get('/api/warning-rules').json()['id']==1
        assert c.get(f"/api/ensembles/{e['id']}").json()['result_sha256']==e['result_sha256']
        assert c.post(f"/api/ensembles/{e['id']}/replay",json={}).json()['passed']
