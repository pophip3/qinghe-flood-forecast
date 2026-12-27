"""分水源线性水库汇流及马斯京根河道演算。"""

import numpy as np
from .constants import DT_H, U_CONV

def route(RS_s, RI, RG, QS0, QI0, QG0, prm):
    """RS_s/RI/RG: 三水源产流序列(mm); QS0/QI0/QG0: 初始出流(m³/s)
       返回 (QS, QI, QG)，单位 m³/s
       线性水库: Q(t)=C·Q(t-1)+(1-C)·U·I(t)，地表/壤中/地下分别用 CS/CI/CG"""
    n = len(RS_s)
    CS, CI, CG = prm["CS"], prm["CI"], prm["CG"]
    QS = np.zeros(n); QI = np.zeros(n); QG = np.zeros(n)
    qs, qi, qg = QS0, QI0, QG0
    for t in range(n):
        qs = CS * qs + (1.0 - CS) * U_CONV * RS_s[t]
        qi = CI * qi + (1.0 - CI) * U_CONV * RI[t]
        qg = CG * qg + (1.0 - CG) * U_CONV * RG[t]
        QS[t], QI[t], QG[t] = qs, qi, qg
    return QS, QI, QG


def muskingum(I, KE, x, dt_h=DT_H):
    """马斯京根河道演算：KE 为河段传播时间(h)，x 为楔蓄权重(0~0.5)"""
    dt = dt_h
    den = KE - KE * x + 0.5 * dt
    C0 = (0.5 * dt - KE * x) / den
    C1 = (0.5 * dt + KE * x) / den
    C2 = (KE - KE * x - 0.5 * dt) / den
    O = np.zeros(len(I))
    O[0] = I[0]
    for t in range(1, len(I)):
        O[t] = C0 * I[t] + C1 * I[t - 1] + C2 * O[t - 1]
    return O

