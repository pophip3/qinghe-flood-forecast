"""Standalone HTTP model service; no forecast database or signing permissions."""
from typing import Literal, Annotated
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import numpy as np
from qinghe_xaj import simulate
from .service import validate_params, engine_identity, engine_version
from .qc import initial_state

Nonnegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]
class SimulationInput(BaseModel):
    rain: list[Nonnegative] = Field(min_length=1,max_length=5000)
    evaporation: list[Nonnegative] = Field(min_length=1,max_length=5000)
    params: dict[str,float]
    state: dict[str,float]
    hydrology_mode: Literal["teaching","conservative"] = "conservative"
    expected_engine_sha256: str
    expected_engine_version: str

class SimulationOutput(BaseModel):
    Q: list[float]
    Q_in: list[float]
    QS: list[float]
    QI: list[float]
    QG: list[float]
    R: list[float]
    E: list[float]
    W: list[float]
    S: list[float]
    RIM: list[float]
    PE: list[float]
    RS_mm: list[float]
    RI_mm: list[float]
    RG_mm: list[float]
    hydrology_mode: Literal["teaching","conservative"]
    state_end: dict[str,float]

class HealthOutput(BaseModel):
    status: Literal["ok"]
    engine_sha256: str
    engine_version: str

class SimulationResponse(HealthOutput):
    output: SimulationOutput

app = FastAPI(title="青河水文模型独立服务",version="1.2.0")

@app.get("/health", response_model=HealthOutput)
def health():
    return {"status":"ok","engine_sha256":engine_identity(),"engine_version":engine_version()}

@app.post("/v1/simulate", response_model=SimulationResponse, responses={409:{"description":"Engine identity mismatch"},422:{"description":"Invalid simulation input"}})
def run(body: SimulationInput):
    if body.expected_engine_sha256 != engine_identity() or body.expected_engine_version != engine_version():
        raise HTTPException(409,"模型实现或运行环境摘要不一致")
    try:
        p = validate_params(body.params)
        s = initial_state("",body.state)
        if any(s[k] > p["SM" if k=="S" else k+"M"] for k in ("WU","WL","WD","S")):
            raise ValueError("初始状态超出容量")
        out = simulate(body.rain,body.evaporation,p,s,hydrology_mode=body.hydrology_mode)
        out = {k:v.tolist() if isinstance(v,np.ndarray) else v for k,v in out.items()}
        return {**health(),"output":out}
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,str(exc))
