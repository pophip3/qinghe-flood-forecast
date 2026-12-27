import json
from datetime import datetime,timezone
from fastapi.testclient import TestClient
from app.main import create_app
from app.store import connect
from app import inspection,notifications
from test_phase2_api import auth_headers

def test_only_signed_products_can_enter_outbox(tmp_path):
    db=tmp_path/'notify.sqlite3'
    with TestClient(create_app(db,scheduler=False)) as client:
        forecaster=auth_headers(client,'forecaster')
        reviewer=auth_headers(client,'reviewer')
        d=next(x for x in client.get('/api/datasets',headers=forecaster).json() if x['event_name']=='event4')
        run=client.post('/api/forecasts',headers=forecaster,json={'dataset_id':d['id']}).json()
        assert client.get('/api/notifications',headers=reviewer).json()==[]
        assert client.get('/api/notifications',headers=forecaster).status_code==403
        path=f"/api/forecasts/{run['id']}"
        assert client.post(path+'/submit',headers=forecaster,json={}).status_code==200
        assert client.post(path+'/sign',headers=forecaster,json={}).status_code==403
        assert client.get('/api/notifications',headers=reviewer).json()==[]
        assert client.post(path+'/sign',headers=reviewer,json={}).status_code==200
        rows=client.get('/api/notifications',headers=reviewer).json()
        assert {x['kind'] for x in rows}=={'issued_product','flood_warning'}
        assert client.post(path+'/sign',headers=reviewer,json={}).status_code==400
        with connect(db) as conn:
            item=conn.execute("SELECT payload_json FROM notification_outbox WHERE kind='issued_product'").fetchone()
            assert json.loads(item[0])['data']==client.get(path+'/product',headers=reviewer).json()

def test_quality_dedup_and_station_report(tmp_path,monkeypatch):
    db=tmp_path/'qc.sqlite3'
    inbox=tmp_path/'inbox';inbox.mkdir()
    monkeypatch.setenv('QINGHE_INBOX_DIR',str(inbox))
    monkeypatch.delenv('QINGHE_NOTIFICATION_URL',raising=False)
    with TestClient(create_app(db,scheduler=False)) as client:
        admin=auth_headers(client,'admin')
        reviewer=auth_headers(client,'reviewer')
        (inbox/'broken.csv').write_text('时间,坏列\n2026-12-26,\n',encoding='utf-8')
        assert client.post('/api/quality/inspect',headers=admin,json={}).status_code==200
        first=client.get('/api/notifications',headers=reviewer).json()
        assert first and all(x['kind']=='quality_alert' for x in first)
        client.post('/api/quality/inspect',headers=admin,json={})
        assert client.get('/api/notifications',headers=reviewer).json()==first
        assert notifications.poll(db)==0
        date=datetime.now(timezone.utc).date().isoformat()
        report=client.get('/api/quality/report?date='+date,headers=reviewer).json()['arrival']
        assert len(report['stations'])==6 and all(x['arrival_rate']==1 for x in report['stations'])
        assert report['unique_files']==4
