"""模型参数名称与流域时间尺度。"""

F_BASIN = 2000.0  # km²
DT_H = 6.0  # h
U_CONV = F_BASIN / (3.6 * DT_H)  # mm/时段 -> m³/s
PARAM_NAMES = [
    "K", "WUM", "WLM", "WDM", "C", "B", "IM", "SM",
    "EX", "KI", "KG", "CS", "CI", "CG", "KE", "X",
]
