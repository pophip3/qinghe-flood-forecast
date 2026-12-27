"""逐时段耦合计算，保持教学模式和守恒模式可对照。"""

import numpy as np
from .constants import PARAM_NAMES
from .evaporation import evapotranspire
from .runoff import runoff, split_sources
from .routing import route, muskingum

def simulate(P, EM, prm, state0, hydrology_mode="teaching"):
    """
    P, EM : 等长序列，时段降雨 / 蒸发皿蒸发 (mm/6h)
    prm   : 参数字典（16 个参数）
    state0: 初始状态 {"WU","WL","WD","S","QS","QI","QG"}
    返回   : dict，含 Q(出口断面流量, 经河道演算, m³/s)、QS/QI/QG(流域汇流后)、
             Q_in(河道演算前)、R、E、W、S 等过程
    """
    if hydrology_mode not in ("teaching", "conservative"):
        raise ValueError("hydrology_mode 仅支持 teaching 或 conservative")
    P = np.asarray(P, float); EM = np.asarray(EM, float)
    if P.ndim != 1 or EM.ndim != 1 or len(P) != len(EM) or len(P) == 0:
        raise ValueError("P、EM 必须为非空且等长的一维数组")
    if not np.isfinite(P).all() or not np.isfinite(EM).all() or np.any(P < 0) or np.any(EM < 0):
        raise ValueError("P、EM 必须有限且非负")
    needed = {"WU","WL","WD","S","QS","QI","QG"}
    if not needed.issubset(state0):
        raise ValueError(f"缺失初始状态: {sorted(needed-set(state0))}")
    if any((not np.isfinite(float(state0[k]))) or float(state0[k]) < 0 for k in needed):
        raise ValueError("初始蓄水与初始出流须有限且非负")
    if any(k not in prm or not np.isfinite(float(prm[k])) for k in PARAM_NAMES):
        raise ValueError("模型参数缺失或包含非有限数")
    if any(prm[k] <= 0 for k in ("WUM","WLM","WDM","SM","KE")):
        raise ValueError("容量与河道传播时间必须为正")
    if any(not (0 <= prm[k] < 1) for k in ("CS","CI","CG")):
        raise ValueError("汇流消退系数必须位于 [0,1) 区间")
    if not (0 <= prm["X"] <= 0.5 and 0 <= prm["IM"] <= 1):
        raise ValueError("X 和不透水面积比 IM 超出物理范围")
    n = len(P)
    WM = prm["WUM"] + prm["WLM"] + prm["WDM"]
    WU = min(state0["WU"], prm["WUM"]); WL = min(state0["WL"], prm["WLM"])
    WD = min(state0["WD"], prm["WDM"]); S = min(state0["S"], prm["SM"])
    QS0 = state0.get("QS", 0.0); QI0, QG0 = state0["QI"], state0["QG"]
    E_a = np.zeros(n); R_a = np.zeros(n); W_a = np.zeros(n); S_a = np.zeros(n)
    RSs = np.zeros(n); RIa = np.zeros(n); RGa = np.zeros(n); RIMa = np.zeros(n); PEa = np.zeros(n)
    for t in range(n):
        W0 = WU + WL + WD                 # 时段初（降雨前）蓄水 → 产流公式用它
        EP = prm["K"] * EM[t]
        E, WU, WL, WD = evapotranspire(P[t], EP, WU, WL, WD, prm)
        PE = P[t] - E
        # 守恒改进：在净雨为正时，按 IM 面积比例划分不透水直接径流；
        # 仅余下 (1-IM) 的净雨进入透水区张力水/蓄满产流模块。
        # 保留教学原版 teaching 以便与原始代码及数据发生机制对照。
        if hydrology_mode == "conservative" and PE > 0:
            PE_soil = PE * (1.0 - prm["IM"])
            RIM = PE * prm["IM"]
        else:
            PE_soil = PE
            RIM = 0.0
        R, RIM_teaching, FR, W_over = runoff(max(PE_soil, 0.0), W0, prm)
        if hydrology_mode == "teaching":
            RIM = RIM_teaching
        W_new = min(W0, WM) + PE_soil - (R - W_over)
        W_new = min(max(W_new, 0.0), WM)
        WU = min(W_new, prm["WUM"])
        WL = min(max(W_new - WU, 0.0), prm["WLM"])
        WD = max(W_new - WU - WL, 0.0)
        RS, RI, RG, S = split_sources(R - W_over, FR, S, prm)
        RSs[t] = RS + RIM + W_over   # 不透水产流与串层溢出直接进入地表
        RIa[t], RGa[t] = RI, RG
        E_a[t], R_a[t], W_a[t], S_a[t] = E, R + RIM, W_new, S
        RIMa[t], PEa[t] = RIM, PE
    QS, QI, QG = route(RSs, RIa, RGa, QS0, QI0, QG0, prm)
    Q_in = QS + QI + QG                     # 流域出口（入库断面）流量
    Q = muskingum(Q_in, prm["KE"], prm["X"])  # 河道演算至青河水文站
    return {"Q": Q, "Q_in": Q_in, "QS": QS, "QI": QI, "QG": QG, "hydrology_mode": hydrology_mode,
            "R": R_a, "E": E_a, "W": W_a, "S": S_a, "RIM": RIMa, "PE": PEa,
            "RS_mm": RSs, "RI_mm": RIa, "RG_mm": RGa,
            "state_end": {"WU": WU, "WL": WL, "WD": WD, "S": S,
                          "QS": QS[-1], "QI": QI[-1], "QG": QG[-1]}}

