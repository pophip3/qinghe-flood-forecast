"""读取十六个新安江模型参数。"""

from .constants import PARAM_NAMES

def load_params(path="params_initial.csv"):
    """读取参数文件，返回参数字典。CSV 需含“参数”“参数值”两列。"""
    import csv
    prm = {}
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            name = row["参数"].strip()
            if name in PARAM_NAMES:
                prm[name] = float(row["参数值"])
    missing = [k for k in PARAM_NAMES if k not in prm]
    if missing:
        raise ValueError(f"参数文件缺少参数: {missing}")
    return prm

