"""洪水数据读取与缺测、负值、时间间隔检查。"""

import pandas as pd

REQUIRED_COLUMNS = [
    "时间", "P_青岭(mm)", "P_石林(mm)", "P_溪口(mm)",
    "P_龙潭(mm)", "P_白沙(mm)", "P_梅溪(mm)",
    "面雨量P(mm)", "蒸发皿EM(mm)", "实测流量Q(m3/s)",
]
DT_HOURS = 6
MISSING_MARK = -999


def load_event(path, strict=False):
    """返回原始数据及问题列表；strict=True 时任何问题都会报错。"""
    df = pd.read_csv(path)
    missing = [name for name in REQUIRED_COLUMNS if name not in df.columns]
    if missing:
        raise ValueError(f"文件缺少必需的数据列: {missing}")

    try:
        times = pd.to_datetime(df["时间"])
    except Exception as exc:
        raise ValueError(f"时间列无法解析: {exc}") from exc
    if times.isna().any():
        raise ValueError("时间列包含空值或无法解析的时间")

    issues = []
    times_text = times.dt.strftime("%Y-%m-%d %H:%M")
    for name in REQUIRED_COLUMNS[1:]:
        raw = df[name]
        numeric = pd.to_numeric(raw, errors="coerce")
        for i in df.index[raw.isna()]:
            issues.append(f"缺测 | 第{i + 2}行({times_text[i]}) | {name}：空值")
        for i in df.index[(numeric == MISSING_MARK) & raw.notna()]:
            issues.append(f"缺测 | 第{i + 2}行({times_text[i]}) | {name}：缺测标记 {MISSING_MARK}")
        for i in df.index[raw.notna() & numeric.isna()]:
            issues.append(f"格式 | 第{i + 2}行({times_text[i]}) | {name}：非数值 {raw[i]}")
        for i in df.index[(numeric < 0) & (numeric != MISSING_MARK) & numeric.notna()]:
            issues.append(f"负值 | 第{i + 2}行({times_text[i]}) | {name}：{raw[i]}")

    hours = times.diff().dt.total_seconds() / 3600.0
    for i in range(1, len(times)):
        if hours[i] <= 0:
            issues.append(f"乱序 | 第{i + 2}行({times_text[i]}) | 时间回退，早于或等于上一行({times_text[i - 1]})")
        elif hours[i] != DT_HOURS:
            issues.append(f"乱序 | 第{i + 2}行({times_text[i]}) | 与上一行间隔 {hours[i]:g} 小时，应为 {DT_HOURS} 小时")

    if strict and issues:
        raise ValueError(f"数据校验未通过，共 {len(issues)} 处问题：\n" + "\n".join(issues))
    return df, issues


def report(path):
    """打印一场洪水的校验结果。"""
    df, issues = load_event(path)
    if not issues:
        print(f"[通过] {path}：{len(df)} 个时段，缺测/负值/乱序检查全部通过")
    else:
        print(f"[未通过] {path}：发现 {len(issues)} 处问题")
        for issue in issues:
            print("  -", issue)
    return issues


if __name__ == "__main__":
    import sys
    report(sys.argv[1] if len(sys.argv) > 1 else "events/event1.csv")
