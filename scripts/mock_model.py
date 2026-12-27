"""Contract mock for integration design; never accepted by forecast service.

Launch: python -m uvicorn scripts.mock_model:app --port 8011
The synthetic values are explicitly tagged, not hydrological predictions.
"""
from fastapi import FastAPI, HTTPException
from app.model_api import SimulationInput, SimulationResponse, HealthOutput
from app.model_client import ARRAYS

app=FastAPI(title="青河模型契约 Mock（非计算引擎）",version="1.2.0")
MOCK_ID="contract-mock-not-a-real-engine"
MOCK_VERSION="fixture-only"

@app.get('/health',response_model=HealthOutput)
def health():
    return {"status":"ok","engine_sha256":MOCK_ID,"engine_version":MOCK_VERSION}

@app.post('/v1/simulate',response_model=SimulationResponse)
def simulate(body:SimulationInput):
    if body.expected_engine_sha256!=MOCK_ID or body.expected_engine_version!=MOCK_VERSION:
        raise HTTPException(409,"Mock identity mismatch")
    if len(body.rain)!=len(body.evaporation):
        raise HTTPException(422,"length mismatch")
    output={key:[0.0]*len(body.rain) for key in ARRAYS}
    output['hydrology_mode']=body.hydrology_mode
    output['state_end']={key:0.0 for key in ("WU","WL","WD","S","QS","QI","QG")}
    return {**health(),'output':output}
