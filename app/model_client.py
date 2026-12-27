"""Numerical-engine gateway: explicit local mode or fail-closed HTTP mode."""
import os
import numpy as np
import httpx
from qinghe_xaj import simulate as local_simulate

ARRAYS = ("Q","Q_in","QS","QI","QG","R","E","W","S","RIM","PE","RS_mm","RI_mm","RG_mm")

class ModelUnavailable(ValueError):
    pass

def endpoint():
    return os.getenv("QINGHE_MODEL_URL", "").rstrip("/")

def timeout():
    return float(os.getenv("QINGHE_MODEL_TIMEOUT_SECONDS", "20"))

def status():
    if not endpoint():
        return {"status":"ok","mode":"in-process"}
    from .service import engine_identity, engine_version
    try:
        with httpx.Client(timeout=min(timeout(), 3), trust_env=False) as client:
            r = client.get(endpoint()+"/health")
            r.raise_for_status()
            result = r.json()
        if result["engine_sha256"] != engine_identity() or result["engine_version"] != engine_version():
            raise ValueError("engine identity mismatch")
        return {"status":"ok","mode":"http"}
    except (httpx.HTTPError, ValueError, KeyError):
        return {"status":"degraded","mode":"http"}

def simulate(P, EM, prm, state0, hydrology_mode="teaching"):
    if not endpoint():
        return local_simulate(P, EM, prm, state0, hydrology_mode=hydrology_mode)
    from .service import engine_identity, engine_version
    try:
        with httpx.Client(timeout=timeout(), trust_env=False) as client:
            response = client.post(endpoint()+"/v1/simulate", json={
                "rain":np.asarray(P,float).tolist(),"evaporation":np.asarray(EM,float).tolist(),
                "params":prm,"state":state0,"hydrology_mode":hydrology_mode,
                "expected_engine_sha256":engine_identity(),"expected_engine_version":engine_version()})
            response.raise_for_status()
            envelope = response.json()
        if envelope["engine_sha256"] != engine_identity() or envelope["engine_version"] != engine_version():
            raise ValueError("identity mismatch")
        result = envelope["output"]
        for name in ARRAYS:
            result[name] = np.asarray(result[name],float)
            if result[name].shape != (len(P),) or not np.isfinite(result[name]).all():
                raise ValueError("invalid model result")
        if (result["hydrology_mode"] != hydrology_mode or
            set(result["state_end"]) != {"WU","WL","WD","S","QS","QI","QG"} or
            not all(np.isfinite(float(v)) for v in result["state_end"].values())):
            raise ValueError("invalid model result metadata")
        return result
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ModelUnavailable("模型服务不可用或返回结果不合法；未回退到本地算法") from exc
