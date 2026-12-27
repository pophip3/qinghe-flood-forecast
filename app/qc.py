"""降雨、蒸发、流量数据质控，不修改原始文件。"""
import io
import csv
import math
import re
from pathlib import Path
import pandas as pd
from .config import ROOT
from data_validator import REQUIRED_COLUMNS

STATIONS = ("青岭", "石林", "溪口", "龙潭", "白沙", "梅溪")
RAIN_COLS = tuple(f"P_{s}(mm)" for s in STATIONS)
STATE_KEYS = ("WU", "WL", "WD", "S", "QS", "QI", "QG")


def station_weights():
    info = pd.read_csv(ROOT / "basin_info.csv").set_index("项目")
    source = str(info.loc["泰森权重", "取值"])
    numbers = []
    for name in STATIONS:
        match = re.search(re.escape(name) + r"\s*([01](?:\.\d+)?)", source)
        if not match:
            raise ValueError(f"流域文件缺少 {name} 站权重")
        numbers.append(float(match.group(1)))
    if any(x < 0 for x in numbers) or abs(sum(numbers) - 1.0) > 1e-10:
        raise ValueError("泰森权重不合法")
    return numbers


def initial_state(event_name, provided=None):
    if provided is None:
        info = pd.read_csv(ROOT / "events_index.csv").set_index("场次编号")
        if event_name not in info.index:
            raise ValueError("新事件必须提供七项初始状态(WU/WL/WD/S/QS/QI/QG)")
        row = info.loc[event_name]
        provided = {k: row[f"初始{k}(mm)"] for k in STATE_KEYS[:4]}
        provided.update({k: row[f"初始{k}(m³/s)"] for k in STATE_KEYS[4:]})
    if not isinstance(provided, dict) or set(provided) != set(STATE_KEYS):
        raise ValueError("初始状态必须恰好包含 WU、WL、WD、S、QS、QI、QG")
    values = {k: float(provided[k]) for k in STATE_KEYS}
    if any(not math.isfinite(v) or v < 0 for v in values.values()):
        raise ValueError("初始状态必须是有限且非负的数")
    return values


def validate_csv(data: bytes):
    issues = []

    def issue(code, row_no, message):
        if len(issues) < 120:
            issues.append({"code": code, "row_no": row_no, "message": message})

    if len(data) > 2_000_000:
        return None, [{"code": "size", "row_no": None, "message": "CSV 超过 2MB 限制"}], None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, [{"code": "encoding", "row_no": None, "message": "请保存为 UTF-8 CSV"}], None
    try:
        df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    except Exception as exc:
        return None, [{"code": "csv", "row_no": None, "message": f"CSV 读取失败: {str(exc)[:120]}"}], text
    header = next(csv.reader(io.StringIO(text)), [])
    if len(header) != len(set(header)):
        issue("columns", 1, "CSV 包含重复列名")
    if df.empty:
        issue("empty", None, "文件没有数据行")
    if len(df) > 5000:
        issue("rows", None, "一次入库最多允许 5000 个时段")
        return df, issues, text
    missing_cols = [x for x in REQUIRED_COLUMNS if x not in df.columns]
    if missing_cols:
        issue("columns", None, "缺少列: " + "、".join(missing_cols))
        return df, issues, text
    if len(df) < 2:
        issue("rows", None, "至少应包含两个连续时段")

    times = pd.to_datetime(df["时间"], errors="coerce", utc=True)
    for i in range(len(df)):
        if pd.isna(times.iloc[i]):
            issue("time", i + 2, "时间无效或为空")
    for i in range(1, len(df)):
        if pd.isna(times.iloc[i]) or pd.isna(times.iloc[i - 1]):
            continue
        step = (times.iloc[i] - times.iloc[i - 1]).total_seconds() / 3600
        if abs(step - 6.0) > 1e-8:
            issue("interval", i + 2, f"时间间隔为 {step:g}h，应严格递增且为 6h")

    numeric = {}
    for col in REQUIRED_COLUMNS[1:]:
        series = pd.to_numeric(df[col], errors="coerce")
        numeric[col] = series
        for i, val in enumerate(series):
            if not math.isfinite(float(val)):
                issue("missing", i + 2, f"{col}: 缺失或非数值")
            elif val == -999:
                issue("missing_mark", i + 2, f"{col}: -999 缺测标记")
            elif val < 0:
                issue("negative", i + 2, f"{col}: 不允许负值 {val:g}")
    if all(numeric[col].notna().all() for col in RAIN_COLS + ("面雨量P(mm)",)):
        p_weighted = sum(numeric[col] * w for col, w in zip(RAIN_COLS, station_weights()))
        diff = (numeric["面雨量P(mm)"] - p_weighted).abs()
        for i, val in enumerate(diff):
            if float(val) > 0.05:
                issue("thiessen", i + 2, f"面雨量与站点加权差 {val:.3f}mm，超过 0.05mm")
    return df, issues, text
