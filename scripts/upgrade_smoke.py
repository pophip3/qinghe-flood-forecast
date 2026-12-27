"""Real-process tests of UC4/UC5, separate engine, and fail-closed degradation."""
import json,time
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from datetime import datetime,timezone
from pathlib import Path
import http_smoke

def run(base,model,model_proc,inbox):
    http_smoke.BASE=base
    admin=http_smoke.login('admin'); operator=http_smoke.login('forecaster'); reviewer=http_smoke.login('reviewer')
    def call(path,token=admin,body=None,method=None,expected=200):
        h={'Authorization':'Bearer '+token,'Content-Type':'application/json'}
        try:
            with urlopen(Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers=h,method=method),timeout=30) as r:
                assert r.status==expected,(path,r.status)
                return json.load(r)
        except HTTPError as e:
            assert e.code==expected,(path,e.code,e.read())
            return json.loads(e.read())
    assert http_smoke.call('/health')['model']['mode']=='http'
    with urlopen(model+'/health') as r: identity=json.load(r)
    event=next(x for x in call('/api/datasets') if x['event_name']=='event4')
    frozen=next(x for x in call('/api/parameters') if x['based_on'] is None)
    candidate_param=call('/api/parameters',body={'scenario':'gray-test','base_id':frozen['id'],'changes':{'X':0.17 if frozen['params']['X']!=0.17 else 0.16},'activate':False})
    release=call('/api/model-versions',body={'name':'candidate-test','parameter_version_id':candidate_param['id']})
    assert release['engine_sha256']==identity['engine_sha256']
    call('/api/model-versions',operator,{'name':'forbidden','parameter_version_id':frozen['id']},expected=403)
    stable=call('/api/model-rollout')['stable_id']
    call('/api/model-rollout',body={'stable_id':stable,'candidate_id':release['id'],'percent':100},method='PUT')
    t=time.monotonic(); a=call('/api/forecasts',operator,{'dataset_id':event['id']}); forecast_seconds=time.monotonic()-t
    assert a['model_version_id']==release['id'] and a['parameter_version_id']==candidate_param['id']
    call('/api/model-rollout',body={'stable_id':stable,'candidate_id':None,'percent':0},method='PUT')
    b=call('/api/forecasts',operator,{'dataset_id':event['id']})
    assert b['model_version_id']==stable and b['parameter_version_id']==frozen['id'] and a['output_sha256']!=b['output_sha256']
    assert call(f"/api/forecasts/{a['id']}/replay",reviewer,{})['passed']
    # QC is evaluated by the running scheduler, not by a manual call.
    fixture=Path(inbox)/'broken.csv'
    fixture.write_text('时间,坏列\n2026-12-26,\n',encoding='utf-8')
    t=time.monotonic()
    for _ in range(15):
        alerts=call('/api/quality/alerts',reviewer)
        found=[x for x in alerts if x['target']=='inbox:broken.csv']
        if found: break
        time.sleep(1)
    else: raise AssertionError('automatic inspection did not issue a notification')
    latency=time.monotonic()-t
    assert found[0]['recipient']=='duty-group'
    ack=call(f"/api/quality/alerts/{found[0]['id']}/ack",reviewer,{})
    assert ack['acknowledged_by']=='reviewer'
    call('/api/quality/inspect',body={})
    assert len([x for x in call('/api/quality/alerts',reviewer) if x['target']=='inbox:broken.csv'])==len(found)
    report=call('/api/quality/report?date='+datetime.now(timezone.utc).date().isoformat(),reviewer)
    assert report['inspections']>=1 and report['alerts']>=1
    # Stopping model must give HTTP503 without writing a fake forecast.
    count=call('/api/overview')['runs']
    model_proc.terminate();model_proc.wait(timeout=10)
    call('/health',expected=503)
    call('/api/forecasts',operator,{'dataset_id':event['id']},expected=503)
    assert call('/api/overview')['runs']==count
    after=call('/api/quality/report?date='+datetime.now(timezone.utc).date().isoformat(),reviewer)
    assert after['forecast_errors']>=1
    return {'model_http':'PASS','engine_sha256':identity['engine_sha256'],'gray_switch':'PASS','gray_distinct_parameters':'PASS','candidate_parameter_id':candidate_param['id'],'stable_parameter_id':frozen['id'],'candidate_X':candidate_param['params']['X'],'stable_X':frozen['params']['X'],'rollback':'PASS',
      'old_candidate_replay':'PASS','role_denial':'PASS','forecast_seconds':round(forecast_seconds,3),
      'automatic_qc':'PASS','alert_latency_seconds':round(latency,3),'acknowledgement':'PASS',
      'deduplication':'PASS','daily_report':after,'model_outage_http_503':'PASS','no_partial_run':'PASS'}
