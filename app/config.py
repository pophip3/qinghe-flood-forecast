from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "runtime" / "qinghe.sqlite3"


def database_path() -> Path:
    return Path(os.environ.get("QINGHE_DB_PATH", str(DEFAULT_DB))).resolve()
