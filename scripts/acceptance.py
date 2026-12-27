"""Run isolated local acceptance without touching the user's database."""
import argparse
from contextlib import contextmanager, closing
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from db_maintenance import copy_database
import http_smoke
import notification_smoke

ROOT = Path(__file__).resolve().parents[1]
ENV = dict(os.environ)
for key in ('QINGHE_NOTIFICATION_URL','QINGHE_NOTIFICATION_SECRET','QINGHE_MODEL_URL','QINGHE_INBOX_DIR'):
    ENV.pop(key,None)
for role in ('admin', 'forecaster', 'reviewer', 'viewer'):
    ENV[f'QINGHE_{role.upper()}_PASSWORD'] = f'QH-{role}-2026'
    os.environ[f'QINGHE_{role.upper()}_PASSWORD'] = f'QH-{role}-2026'


def command(*args):
    return subprocess.check_output(args, cwd=ROOT, env=ENV, text=True, encoding='utf-8', stderr=subprocess.STDOUT, timeout=180)


@contextmanager
def process(module,env):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    with tempfile.TemporaryFile() as log:
        proc=subprocess.Popen([sys.executable,'-m','uvicorn',module,'--host','127.0.0.1','--port',str(port)],cwd=ROOT,env=env,stdout=log,stderr=log)
        try:
            for _ in range(120):
                if proc.poll() is not None: break
                try:
                    with urlopen(base+'/health',timeout=1) as r:
                        if json.load(r)['status']=='ok': break
                except OSError: time.sleep(.25)
            else: raise RuntimeError('Service did not become healthy')
            if proc.poll() is not None:
                log.seek(0);raise RuntimeError(log.read().decode(errors='replace'))
            yield base,proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=10)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()

@contextmanager
def server(db,with_model=False):
    env={**ENV,'QINGHE_DB_PATH':str(db),'QINGHE_QC_INTERVAL_SECONDS':'5',
         'QINGHE_INBOX_DIR':str(Path(db).parent/'inbox')}
    Path(env['QINGHE_INBOX_DIR']).mkdir(exist_ok=True)
    with process('app.model_api:app',env) as (model,model_proc):
        with process('app.main:app',{**env,'QINGHE_MODEL_URL':model}) as (base,proc):
            yield (base,model,model_proc) if with_model else base


def snapshot(base, run_id):
    http_smoke.BASE = base
    token = http_smoke.login('reviewer')
    get = lambda path: http_smoke.call(path, token)
    url = f'/api/forecasts/{run_id}'
    return {'product':get(url+'/product'), 'snapshot':get(url+'/snapshot'),
            'warning':get(url+'/warning'), 'notification_status':get('/api/notifications'),
            'ensembles':[get(f"/api/ensembles/{x['id']}") for x in get('/api/ensembles')],
            'corrections':[get(f"/api/corrections/{x['id']}") for x in get('/api/corrections')]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--skip-pytest',action='store_true',help='Explicit partial acceptance when pytest unavailable')
    parser.add_argument('--browser', action='store_true', help='Also run real browser smoke (requires Playwright)')
    args = parser.parse_args()
    result = {'status':'PARTIAL_PASS','local_checks':'RUNNING'}
    result['pytest'] = 'NOT_RUN (explicit skip)' if args.skip_pytest else command(sys.executable, '-m','pytest','tests','-q').strip()
    print(result['pytest'], flush=True)
    result['openapi'] = command(sys.executable, 'scripts/export_openapi.py','--check').strip()
    print(result['openapi'], flush=True)
    result['javascript'] = 'PASS' if shutil.which('node') and command('node','--check','app/static/site.js') == '' else 'NOT_RUN'
    command(sys.executable,'-m','compileall','-q','app','qinghe_xaj','scripts')
    with tempfile.TemporaryDirectory(prefix='qinghe-acceptance-') as tmp:
        source, backup, restored = [Path(tmp)/name for name in ('live.sqlite3','backup.sqlite3','restored.sqlite3')]
        secret='acceptance-local-only'
        with notification_smoke.receiver(secret) as (url,received,attempts):
            ENV.update(QINGHE_NOTIFICATION_URL=url,QINGHE_NOTIFICATION_SECRET=secret)
            with server(source,with_model=True) as (base,model,model_proc):
                result['http'] = json.loads(command(sys.executable,'scripts/http_smoke.py',base))
                http_smoke.BASE = base
                result['version'] = http_smoke.call('/health')['version']
                rid = result['http']['run_id']
                import upgrade_smoke
                result['upgrade']=upgrade_smoke.run(base,model,model_proc,Path(tmp)/'inbox')
                result['notification']=notification_smoke.verify(base,received,attempts,rid)
                # Model failure check runs last; stored products remain queryable.
                before = snapshot(base,rid)
                copy_database(source, backup)
                print('HTTP workflow and online backup: PASS', flush=True)
        ENV.pop('QINGHE_NOTIFICATION_URL',None);ENV.pop('QINGHE_NOTIFICATION_SECRET',None)
        copy_database(backup, restored, restore=True)
        with closing(sqlite3.connect(restored)) as db:
            counts = {t: db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in ('forecast_runs','forecast_points','reviews','audit_events','ensembles','corrections','sessions','notification_outbox')}
            assert counts['sessions'] == 0 and counts['corrections'] == 2
        with server(restored) as base:
            after = snapshot(base, rid)
            assert after == before, 'Restored records differ'
            token = http_smoke.login('reviewer')
            assert http_smoke.call(f'/api/forecasts/{rid}/replay',token,{})['passed']
            for category in ('ensembles','corrections'):
                for entry in after[category]:
                    assert http_smoke.call(f"/api/{category}/{entry['id']}/replay",token,{})['passed']
        result['backup_restore'] = {'status':'PASS','records':counts,'product_and_snapshots_equal':True,'all_replays_passed':True}
        print('Restored product, warning, ensembles, corrections and replay: PASS', flush=True)
    result['local_checks'] = 'PARTIAL_PASS' if args.skip_pytest else 'PASS'
    result['browser'] = 'NOT_RUN (requires real browser)'
    if args.browser:
        try:
            result['browser'] = command(sys.executable,'scripts/browser_smoke.py').strip()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            result['browser'] = 'FAILED: ' + str(getattr(exc, 'output', '') or exc)[-2000:]
            result['status'] = 'PARTIAL_PASS'
            result['browser_status'] = 'BLOCKED_OR_FAILED (review browser log)'
    result['docker'] = 'NOT_RUN (run Compose acceptance separately)'
    result['remote_ci']='NOT_RUN (remote repository required)'
    if args.browser and result.get('browser_status'):
        result['local_checks']='PARTIAL_PASS'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if args.browser and result.get('browser_status'):
        sys.exit(1)


if __name__=='__main__':
    main()
