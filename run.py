"""运行洪水预报和参数分析。"""
from run_project import main as forecast
from analysis_peak_equifinality import main as analyze

if __name__ == "__main__":
    forecast()
    analyze()
