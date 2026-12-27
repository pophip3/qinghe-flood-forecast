"""Causality, numerical update, permissions and immutable correction history."""
import json
import numpy as np
import pytest
from fastapi.testclient import TestClient
from app.main import create_app
from app.correction import rolling_route
from app.store import connect
from test_phase2_api import auth_headers, dataset_by_event


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path/'corrections.sqlite3',scheduler=False)) as c:
        c.headers.update(auth_headers(c,'admin'))
        yield c


def run(client):
    response=client.post('/api/forecasts',json={'dataset_id':dataset_by_event(client,'event4')['id']})
    assert response.status_code==200,response.text
    return response.json()


def start(client,r,steps=12,gain=.5):
    response=client.post(f"/api/forecasts/{r['id']}/corrections",json={'observed_steps':steps,'gain':gain})
    assert response.status_code==200,response.text
    return response.json()


def step(client,a,seq,observed=None):
    return client.post(f"/api/corrections/{a['id']}/advance",json={'seq':seq,'observed':observed})


def test_hand_computed_state_update():
    # KE=6, X=0 -> coefficients 1/3, 1/3, 1/3; first observation corrects 10 to 15.
    prior,analysis,volume=rolling_route([10,10,10],[10,10,10],[20],.5,6,0)
    assert np.allclose(prior,[10,35/3,95/9])
    assert np.allclose(analysis,[15,35/3,95/9])
    assert volume.tolist()==[108000,0,0]


def test_gain_zero_reproduces_baseline(client):
    r=run(client); z=start(client,r,20,0)['result']
    assert np.allclose(z['prior'][:20],z['baseline'][:20])
    assert np.allclose(z['forecast'][20:],z['baseline'][20:])
    assert z['net_storage_increment_m3']==0


def test_cutoff_masks_all_future_observations(client):
    r=run(client); z=start(client,r,12)['result']
    assert z['observed'][12:]==[None]*28 and z['analysis'][12:]==[None]*28
    assert z['prior'][12:]==[None]*28 and z['forecast'][:12]==[None]*12
    assert z['next_forecast']==z['forecast'][12]
    assert z['observed_steps']==12 and z['total_steps']==40
    assert np.allclose(z['analysis'][:12],np.array(z['prior'][:12])+.5*(np.array(z['observed'][:12])-np.array(z['prior'][:12])))


def test_next_observation_does_not_change_its_prior(client):
    r=run(client); a=start(client,r,12)
    low=step(client,a,12,20).json(); high=step(client,a,12,500).json()
    assert low['result']['prior'][:13]==high['result']['prior'][:13]
    assert low['result']['prior'][12]==a['result']['next_forecast']
    assert low['result']['analysis'][:12]==high['result']['analysis'][:12]
    assert high['result']['next_forecast']>low['result']['next_forecast']
    assert high['parent_id']==a['id'] and high['spec']['origins'][-1]=='submitted'
    assert client.get(f"/api/corrections/{a['id']}").json()==a


def test_archive_advance_matches_direct_replay(client):
    r=run(client); a=start(client,r,12)
    b=step(client,a,12).json(); direct=start(client,r,13)
    assert b['result_sha256']==direct['result_sha256'] and b['spec_sha256']==direct['spec_sha256']
    assert client.post(f"/api/corrections/{b['id']}/replay",json={}).json()['passed']
    assert len(client.get('/api/corrections').json())==3


def test_no_observation_and_last_step(client):
    r=run(client); a=start(client,r,0); z=a['result']
    assert z['one_step_prefix_rmse'] is None and z['observed']==[None]*40
    assert np.allclose(z['forecast'],z['baseline'])
    b=start(client,r,39); last=step(client,b,39).json()
    assert last['result']['next_forecast'] is None and last['result']['forecast']==[None]*40
    assert step(client,last,40).status_code==400


def test_bounds_and_roles(client):
    r=run(client); a=start(client,r); url=f"/api/forecasts/{r['id']}/corrections"
    assert client.post(url,json={'observed_steps':41}).status_code==400
    assert client.post(url,json={'gain':1.01}).status_code==422
    assert step(client,a,13).status_code==400 and step(client,a,11).status_code==400
    assert step(client,a,12,-1).status_code==422
    viewer=auth_headers(client,'viewer')
    assert client.post(url,json={},headers=viewer).status_code==403
    assert client.post(f"/api/corrections/{a['id']}/advance",json={'seq':12},headers=viewer).status_code==403
    assert client.get(f"/api/corrections/{a['id']}",headers=viewer).status_code==200
    assert client.get('/api/corrections',headers={'Authorization':''}).status_code==401


def test_base_forecast_and_switch_unchanged(client):
    r=run(client); url=f"/api/forecasts/{r['id']}"; old=client.get(url).json(); a=start(client,r)
    assert client.post('/api/parameters',json={'scenario':'new','changes':{'X':.17},'activate':True}).status_code==200
    assert client.get(url).json()==old
    assert client.post(f"/api/corrections/{a['id']}/replay",json={}).json()['passed']


def test_corrupted_observations_and_source_detected(client):
    r=run(client); a=start(client,r); b=start(client,r)
    with connect(client.app.state.db_path,write=True) as db:
        spec=a['spec']; spec['observations'][0]+=1
        db.execute('UPDATE corrections SET spec_json=? WHERE id=?',(json.dumps(spec),a['id']))
    assert not client.post(f"/api/corrections/{a['id']}/replay",json={}).json()['passed']
    assert step(client,a,12).status_code==400
    with connect(client.app.state.db_path,write=True) as db:
        db.execute("UPDATE forecast_runs SET input_snapshot='bad' WHERE id=?",(r['id'],))
    assert not client.post(f"/api/corrections/{b['id']}/replay",json={}).json()['passed']
    assert client.post(f"/api/forecasts/{r['id']}/corrections",json={}).status_code==400


def test_correction_persists_after_restart(tmp_path):
    path=tmp_path/'persistent.sqlite3'
    with TestClient(create_app(path,scheduler=False)) as c:
        c.headers.update(auth_headers(c,'admin')); a=start(c,run(c)); b=step(c,a,12).json()
    with TestClient(create_app(path,scheduler=False)) as c:
        c.headers.update(auth_headers(c,'admin'))
        assert c.get(f"/api/corrections/{b['id']}").json()==b
        assert c.post(f"/api/corrections/{b['id']}/replay",json={}).json()['passed']
