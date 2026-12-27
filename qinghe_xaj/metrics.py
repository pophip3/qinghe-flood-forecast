"""洪水过程拟合评价指标。"""

import numpy as np

def dc_coefficient(Q_obs, Q_sim):
    """确定性系数 DC = 1 - Σ(Qobs-Qsim)²/Σ(Qobs-Q̄obs)²"""
    Q_obs = np.asarray(Q_obs, float); Q_sim = np.asarray(Q_sim, float)
    if Q_obs.shape != Q_sim.shape or Q_obs.ndim != 1 or len(Q_obs) == 0:
        raise ValueError("DC 需要等长且非空的一维序列")
    if not np.isfinite(Q_obs).all() or not np.isfinite(Q_sim).all():
        raise ValueError("DC 输入包含非有限数")
    den = np.sum((Q_obs-Q_obs.mean())**2)
    if den <= 1e-12:
        raise ValueError("观测序列方差为零，DC 未定义")
    return float(1.0 - np.sum((Q_obs-Q_sim)**2)/den)


def rmse(Q_obs, Q_sim):
    Q_obs=np.asarray(Q_obs,float);Q_sim=np.asarray(Q_sim,float)
    if Q_obs.shape != Q_sim.shape or Q_obs.ndim != 1 or len(Q_obs)==0:
        raise ValueError("RMSE 需要等长且非空的一维序列")
    if not np.isfinite(Q_obs).all() or not np.isfinite(Q_sim).all():
        raise ValueError("RMSE 输入包含非有限数")
    return float(np.sqrt(np.mean((Q_obs-Q_sim)**2)))

