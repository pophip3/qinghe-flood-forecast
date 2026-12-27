"""Generate report figures from fresh API calculations, without a persistent demo database."""
import sys
import tempfile
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.main import create_app
from app.auth import DEMO_PASSWORDS


def main(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        with TestClient(create_app(Path(tmp)/'demo.sqlite3', scheduler=False)) as client:
            def request(path, body=None):
                r = client.get(path) if body is None else client.post(path, json=body)
                r.raise_for_status()
                return r.json()
            auth=request('/api/auth/login',{'username':'forecaster','password':DEMO_PASSWORDS['forecaster']})
            client.headers['Authorization']='Bearer '+auth['access_token']
            event=next(d for d in request('/api/datasets') if d['event_name']=='event4')
            r=request('/api/forecasts',{'dataset_id':event['id']})
            url=f"/api/forecasts/{r['id']}"
            c=request(url+'/corrections',{'observed_steps':12,'gain':.5})
            result=request(f"/api/corrections/{c['id']}/advance",{'seq':12})['result']
            ens=request(url+'/ensembles',{'members':20,'spread':.2,'seed':47})['result']
    hours=np.arange(len(result['time']))*6
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':9,'axes.spines.top':False,'axes.spines.right':False})
    fig,ax=plt.subplots(figsize=(7,2.8),layout='constrained')
    k=result['observed_steps'];ax.axvspan(hours[k-1]+3,hours[-1],color='#e8f0f4',label='Forecast interval')
    ax.plot(hours,result['baseline'],'--',lw=1.5,color='#87959b',label='Baseline')
    ax.plot(hours[:k],result['observed'][:k],'o-',ms=3,lw=1.3,color='#252e34',label='Available observations')
    ax.plot(hours[:k],result['analysis'][:k],'.-',lw=1.3,color='#b97936',label='Updated state')
    ax.plot(hours[k-1:], [result['analysis'][k-1]]+result['forecast'][k:],color='#206b86',lw=1.8,label='Rolling forecast')
    ax.set(xlabel='Elapsed time (h)',ylabel='Discharge (m³/s)',xlim=(hours[0],hours[-1]));ax.grid(axis='y',alpha=.18);ax.legend(ncol=3,fontsize=7.7,loc='lower center',bbox_to_anchor=(.5,1.015),frameon=False);fig.savefig(output/'rolling_event4.png',dpi=180);plt.close(fig)
    fig,ax=plt.subplots(figsize=(7,2.8),layout='constrained')
    ax.fill_between(hours,ens['p05'],ens['p95'],color='#c6dce3',label='P05–P95')
    ax.plot(hours,ens['p50'],lw=1.7,color='#206b86',label='P50')
    ax.plot(hours,ens['baseline'],'--',lw=1.5,color='#aa6c31',label='Baseline')
    ax.set(xlabel='Elapsed time (h)',ylabel='Discharge (m³/s)',xlim=(hours[0],hours[-1]));ax.grid(axis='y',alpha=.18);ax.legend(loc='upper right',fontsize=8);fig.savefig(output/'ensemble_event4.png',dpi=180);plt.close(fig)
    print('Generated two figures from calculated API records.')


if __name__=='__main__':
    main(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'results'/'figures')
