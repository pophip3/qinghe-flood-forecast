"""Exercise the running API through real HTTP, using classroom accounts."""
import json
import os
import sys
import time
import csv,io,math
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE = sys.argv[1].rstrip('/') if len(sys.argv)>1 else 'http://127.0.0.1:8000'


def call(path, token=None, body=None):
    headers = {'Accept':'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if body is not None:
        headers['Content-Type'] = 'application/json'
    req = Request(BASE+path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    with urlopen(req,timeout=25) as response:
        return json.load(response)


def login(role):
    password = os.getenv(f'QINGHE_{role.upper()}_PASSWORD', f'QH-{role}-2026')
    return call('/api/auth/login',body={'username':role,'password':password})['access_token']


def main():
    assert call('/health')['status']=='ok'
    forecaster=login('forecaster');reviewer=login('reviewer')
    datasets=call('/api/datasets',forecaster)
    params=call('/api/parameters',forecaster)
    frozen=next(x for x in params if x['based_on'] is None and x['scenario']=='一期冻结方案')
    event=next(x for x in datasets if x['event_name']=='event4' and x['version']==1)
    started=time.monotonic()
    result=call('/api/forecasts',forecaster,{'dataset_id':event['id'],'parameter_version_id':frozen['id']})
    url=f"/api/forecasts/{result['id']}"
    assert abs(result['metrics']['DC']-0.9989764693692992)<1e-8
    assert abs(result['metrics']['RMSE(m³/s)']-3.6418052355495294)<1e-6
    assert result['balance']['水量检验'].startswith('通过')
    try:
        call(url+'/product',reviewer)
        raise AssertionError('unsigned product was exported')
    except HTTPError as e:
        assert e.code==409
    assert call(url+'/submit',forecaster,{'note':'HTTP 验收'})['status']=='pending'
    assert call(url+'/sign',reviewer,{'note':'HTTP 验收通过'})['status']=='issued'
    assert len(call(url+'/product',reviewer)['points'])==40
    chain_seconds=round(time.monotonic()-started,3)
    assert call(url+'/replay',reviewer,{})['passed'] is True
    rule=call('/api/warning-rules',forecaster)
    peak=max(x['simulated'] for x in call(url,forecaster)['points'])
    level='severe' if peak>=rule['severe'] else 'watch' if peak>=rule['watch'] else None
    if level:
        msg=next(x for x in call('/api/warnings',reviewer)['items'] if x['run_id']==result['id'])
        assert msg['level']==level and msg['peak']==peak
        assert call(f"/api/warnings/{result['id']}/read",reviewer,{})['read']
    ensemble=call(url+'/ensembles',forecaster,{'members':20,'spread':.2,'seed':47})
    z=ensemble['result']
    assert len(z['member_flows'])==20 and len(z['p50'])==40
    assert z['max_balance_residual_mm']<1e-7
    assert all(a<=b<=c for a,b,c in zip(z['p05'],z['p50'],z['p95']))
    assert call(f"/api/ensembles/{ensemble['id']}/replay",reviewer,{})['passed']
    correction=call(url+'/corrections',forecaster,{'observed_steps':12,'gain':.5})
    cr=correction['result']
    assert cr['observed'][12:]==[None]*28 and cr['forecast'][:12]==[None]*12
    advanced=call(f"/api/corrections/{correction['id']}/advance",forecaster,{'seq':12})
    ar=advanced['result']
    assert ar['observed_steps']==13 and ar['prior'][12]==cr['next_forecast']
    assert call(f"/api/corrections/{advanced['id']}/replay",reviewer,{})['passed']
    assert call(url+'/product',reviewer)['points']==call(url+'/product',forecaster)['points']
    with urlopen(Request(BASE+url+'/errors',headers={'Authorization':'Bearer '+reviewer})) as r:
        errors=list(csv.DictReader(io.StringIO(r.read().decode('utf-8-sig'))))
    assert len(errors)==40 and abs(math.sqrt(sum(float(e['squared_error_m6s2']) for e in errors)/40)-result['metrics']['RMSE(m³/s)'])<1e-8
    expected=json.loads((Path(__file__).resolve().parents[1]/'golden/expected_metrics.json').read_text())
    golden={}
    for name,ref in expected.items():
        ds=next(x for x in datasets if x['event_name']==name and x['version']==1)
        run=result if name=='event4' else call('/api/forecasts',forecaster,{'dataset_id':ds['id'],'parameter_version_id':frozen['id']})
        points=call(f"/api/forecasts/{run['id']}",forecaster)['points']
        dc=run['metrics']['DC'];rmse=run['metrics']['RMSE(m³/s)'];res=run['balance']['全链路最大时段残差(mm)']
        assert abs(dc-ref['DC'])<1e-8 and abs(rmse-ref['RMSE(m3/s)'])<1e-6
        assert res<1e-7 and len(points)==ref['periods']
        golden[name]={'DC':dc,'RMSE':rmse,'balance_mm':res,'points':len(points)}
    print(json.dumps({'golden':golden,'forecast_sign_export_seconds':chain_seconds,'unsigned_export_denied':True,'error_csv_rows':len(errors),'status':'PASS'  ,'run_id':result['id'],'DC':result['metrics']['DC'],
                      'RMSE':result['metrics']['RMSE(m³/s)'],'points':40,'product':'issued','warning':level,'peak':peak,
                      'ensemble_members':z['members'],'ensemble_peak_min':min(z['member_peaks']),
                      'ensemble_peak_max':max(z['member_peaks']),'ensemble_max_balance_mm':z['max_balance_residual_mm'],
                      'ensemble_replay':True,'correction_steps':ar['observed_steps'],'correction_gain':ar['gain'],
                      'correction_cutoff':ar['cutoff_time'],'correction_baseline_rmse':ar['baseline_prefix_rmse'],
                      'correction_one_step_rmse':ar['one_step_prefix_rmse'],'correction_next_forecast':ar['next_forecast'],
                      'correction_net_storage_m3':ar['net_storage_increment_m3'],'correction_replay':True},ensure_ascii=False))


if __name__=='__main__':
    main()
