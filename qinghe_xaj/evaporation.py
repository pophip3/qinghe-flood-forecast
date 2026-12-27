"""三层蒸散发计算。"""

def evapotranspire(P, EP, WU, WL, WD, prm):
    """P: 时段降雨(mm); EP: 时段蒸散发能力(mm); 返回 (E, WU, WL, WD)"""
    WUM, WLM, C = prm["WUM"], prm["WLM"], prm["C"]
    if WU + P >= EP:
        EU, EL, ED = EP, 0.0, 0.0
    else:
        EU = WU + P
        if WL >= C * WLM:
            EL, ED = min((EP - EU) * WL / WLM, WL), 0.0
        elif WL >= C * (EP - EU):
            EL, ED = C * (EP - EU), 0.0
        else:
            EL = WL
            ED = min(C * (EP - EU) - EL, WD)   # 深层蒸散发不超过深层蓄水
    WU = WU + P - EU
    WL = WL - EL
    WD = WD - ED
    return EU + EL + ED, WU, WL, WD

