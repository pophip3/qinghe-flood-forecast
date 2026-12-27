"""旧版导入兼容入口；实际实现位于 qinghe_xaj/。"""

from qinghe_xaj import (
    F_BASIN, DT_H, U_CONV, PARAM_NAMES, load_params,
    evapotranspire, runoff, split_sources, route, muskingum,
    simulate, dc_coefficient, rmse,
)

if __name__ == "__main__":
    params = {**load_params(), "WUM": 20.0, "WLM": 60.0, "WDM": 20.0, "B": 0.3}
    r, _rim, fr, _overflow = runoff(36.0, 80.0, params)
    print(f"课程算例：R={r:.2f} mm，FR={fr:.3f}")
