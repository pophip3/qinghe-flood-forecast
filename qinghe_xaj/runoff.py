"""蓄满产流与自由水库三水源划分。"""

def runoff(PE, W, prm):
    """PE: 时段净雨(mm); W: 时段初（降雨前）流域土壤蓄水(mm)
       返回 (R, RIM, FR, W_over)；W_over 为超过 WM 的异常滞蓄（正常为 0）"""
    WM = prm["WUM"] + prm["WLM"] + prm["WDM"]
    B, IM = prm["B"], prm["IM"]
    W_over = max(W - WM, 0.0)   # 土层串层溢出的水，直接产流
    W = min(W, WM)
    if PE <= 0.0:
        return W_over, 0.0, 0.0, W_over
    WMM = WM * (1.0 + B)
    A0 = WMM * (1.0 - (1.0 - W / WM) ** (1.0 / (1.0 + B)))
    if PE + A0 < WMM:
        R = PE - WM + W + WM * (1.0 - (PE + A0) / WMM) ** (1.0 + B)
    else:
        R = PE - (WM - W)
    R = max(R, 0.0) + W_over
    RIM = PE * IM               # 不透水面积直接产流
    FR = max(R - W_over, 0.0) / PE   # 透水面积产流比（供水水源划分用）
    return R, RIM, FR, W_over


def split_sources(R_perm, FR, S, prm):
    """R_perm: 透水面积产流 R-W_over(mm); S: 自由水蓄水(mm)
       返回 (RS, RI, RG, S_new)"""
    SM, EX, KI, KG = prm["SM"], prm["EX"], prm["KI"], prm["KG"]
    S = min(max(S, 0.0), SM)   # 容错：率定中 SM 变小时自由水蓄量不越界
    if R_perm <= 0.0 or FR <= 0.0:
        return 0.0, 0.0, 0.0, S
    SMM = SM * (1.0 + EX)
    AU = SMM * (1.0 - (1.0 - S / SM) ** (1.0 / (1.0 + EX)))
    if R_perm + AU < SMM:
        RB = FR * (R_perm - (SM - S) + SM * (1.0 - (R_perm + AU) / SMM) ** (1.0 + EX))
    else:
        RB = FR * (R_perm - SM + S)
    RI = KI * S * FR
    RG = KG * S * FR
    if RI + RG > RB:          # 壤中流+地下径流不超过总出流，等比缩减保证守恒
        f = RB / (RI + RG)
        RI, RG = RI * f, RG * f
    RS = max(RB - RI - RG, 0.0)
    S_raw = S + R_perm - RB
    S_new = min(max(S_raw, 0.0), SM)
    RS = RS + max(S_raw - SM, 0.0)
    return RS, RI, RG, S_new

