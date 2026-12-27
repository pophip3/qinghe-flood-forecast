"""Database snapshot checks, including live WAL and restored forecast replay."""
import sqlite3
import pytest
from fastapi.testclient import TestClient
from app.main import create_app
from app.auth import DEMO_PASSWORDS
from scripts.db_maintenance import copy_database


def login(client, role):
    r = client.post('/api/auth/login', json={'username': role, 'password': DEMO_PASSWORDS[role]})
    assert r.status_code == 200
    return {'Authorization': 'Bearer ' + r.json()['access_token']}


def test_online_backup_and_restored_product(tmp_path):
    source, backup, restored = [tmp_path / n for n in ('live.db', 'snapshot.db', 'restored.db')]
    with TestClient(create_app(source, scheduler=False)) as client:
        forecaster, reviewer = login(client, 'forecaster'), login(client, 'reviewer')
        event = next(x for x in client.get('/api/datasets', headers=forecaster).json() if x['event_name'] == 'event4')
        run = client.post('/api/forecasts', json={'dataset_id':event['id']}, headers=forecaster).json()
        url = f"/api/forecasts/{run['id']}"
        assert client.post(url+'/submit', json={}, headers=forecaster).status_code == 200
        assert client.post(url+'/sign', json={}, headers=reviewer).status_code == 200
        product = client.get(url+'/product', headers=reviewer).json()
        with sqlite3.connect(source) as live:
            assert live.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
            before = live.execute('SELECT COUNT(*) FROM audit_events').fetchone()[0]
            copy_database(source, backup)
            assert live.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] >= 2
    copy_database(backup, restored, restore=True)
    with sqlite3.connect(restored) as db:
        assert db.execute('SELECT COUNT(*) FROM audit_events').fetchone()[0] == before
        assert db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 0
    with TestClient(create_app(restored, scheduler=False)) as client:
        assert client.get('/api/auth/me', headers=reviewer).status_code == 401
        reviewer = login(client, 'reviewer')
        assert client.get(url+'/product', headers=reviewer).json() == product
        assert client.post(url+'/replay', json={}, headers=reviewer).json()['passed']


@pytest.mark.parametrize('suffix', ['', '-wal', '-shm', '-journal'])
def test_no_overwrite(tmp_path, suffix):
    source, dest = tmp_path/'source.db', tmp_path/'destination.db'
    source.write_bytes(b'source')
    existing = tmp_path / (dest.name + suffix)
    existing.write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        copy_database(source, dest, restore=True)
    assert existing.read_bytes() == b'keep'


def test_invalid_snapshot_removed(tmp_path):
    source, dest = tmp_path/'invalid.db', tmp_path/'output.db'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE other (id INTEGER)')
    with pytest.raises(ValueError, match='Not a Qinghe'):
        copy_database(source, dest)
    assert not dest.exists()


def test_missing_source_no_created_file(tmp_path):
    dest = tmp_path/'output.db'
    with pytest.raises(FileNotFoundError):
        copy_database(tmp_path/'missing.db', dest)
    assert not dest.exists()
