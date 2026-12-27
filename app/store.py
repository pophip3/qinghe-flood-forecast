"""SQLite 数据存储与版本化记录。"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(path, write=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize(path):
    with connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS ingestions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event_name TEXT NOT NULL, file_name TEXT NOT NULL,
          uploaded_at TEXT NOT NULL, sha256 TEXT NOT NULL,
          status TEXT NOT NULL, issue_count INTEGER NOT NULL,
          source TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS qc_issues (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ingestion_id INTEGER NOT NULL REFERENCES ingestions(id),
          code TEXT NOT NULL, row_no INTEGER, message TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS datasets (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ingestion_id INTEGER NOT NULL UNIQUE REFERENCES ingestions(id),
          event_name TEXT NOT NULL, version INTEGER NOT NULL,
          created_at TEXT NOT NULL, csv_text TEXT NOT NULL,
          initial_state_json TEXT NOT NULL, sha256 TEXT NOT NULL,
          UNIQUE(event_name, version)
        );
        CREATE TABLE IF NOT EXISTS parameter_versions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          scenario TEXT NOT NULL, version INTEGER NOT NULL,
          params_json TEXT NOT NULL, sha256 TEXT NOT NULL,
          based_on INTEGER REFERENCES parameter_versions(id),
          is_active INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL,
          UNIQUE(scenario, version)
        );
        CREATE TABLE IF NOT EXISTS forecast_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          dataset_id INTEGER NOT NULL REFERENCES datasets(id),
          parameter_version_id INTEGER NOT NULL REFERENCES parameter_versions(id),
          created_at TEXT NOT NULL, status TEXT NOT NULL,
          triggered_by TEXT NOT NULL, operator TEXT NOT NULL,
          input_snapshot TEXT NOT NULL, params_snapshot TEXT NOT NULL,
          state_snapshot TEXT NOT NULL, metrics_json TEXT NOT NULL,
          balance_json TEXT NOT NULL, output_sha256 TEXT NOT NULL,
          signed_at TEXT, signer TEXT, sign_note TEXT
        );
        CREATE TABLE IF NOT EXISTS forecast_points (
          run_id INTEGER NOT NULL REFERENCES forecast_runs(id),
          seq INTEGER NOT NULL, time_label TEXT NOT NULL,
          rainfall REAL NOT NULL, evaporation REAL NOT NULL,
          observed REAL NOT NULL, simulated REAL NOT NULL,
          PRIMARY KEY(run_id,seq)
        );
        CREATE TABLE IF NOT EXISTS schedules (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          dataset_id INTEGER NOT NULL REFERENCES datasets(id),
          parameter_version_id INTEGER REFERENCES parameter_versions(id),
          interval_minutes INTEGER NOT NULL,
          next_run_utc TEXT NOT NULL,
          enabled INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL, last_run_id INTEGER REFERENCES forecast_runs(id)
        );
        CREATE TABLE IF NOT EXISTS audit_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          timestamp TEXT NOT NULL,
          operator TEXT NOT NULL,
          action TEXT NOT NULL, target_type TEXT NOT NULL,
          target_id INTEGER, detail_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users (
          username TEXT PRIMARY KEY, role TEXT NOT NULL,
          salt TEXT NOT NULL, password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
          token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username),
          expires_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reviews (
          id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES forecast_runs(id),
          action TEXT NOT NULL, operator TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_datasets_event ON datasets(event_name, version);
        CREATE INDEX IF NOT EXISTS idx_runs_time ON forecast_runs(created_at);
        CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_events(timestamp);
        """)

        from .extensions import initialize_extensions
        initialize_extensions(conn)
        from .correction import initialize_corrections
        initialize_corrections(conn)

        from .releases import initialize as init_releases
        from .inspection import initialize as init_inspection
        init_releases(conn)
        init_inspection(conn)
        from .notifications import initialize as init_notifications
        init_notifications(conn)

        # Upgrade existing MVP databases without discarding runs.
        migrations = {
            "ingestions": {"raw_content": "BLOB", "hash_scope": "TEXT"},
            "parameter_versions": {"archived_at": "TEXT", "archived_by": "TEXT"},
            "forecast_runs": {"input_sha256": "TEXT", "params_sha256": "TEXT", "state_sha256": "TEXT",
                              "engine_sha256": "TEXT", "engine_version": "TEXT", "submitted_by": "TEXT", "model_version_id": "INTEGER REFERENCES model_versions(id)"},
        }
        for table, columns in migrations.items():
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            for name, sqltype in columns.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sqltype}")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active ON parameter_versions(is_active) WHERE is_active=1")


def log(conn, operator, action, target_type, target_id, detail=None):
    conn.execute(
      "INSERT INTO audit_events(timestamp,operator,action,target_type,target_id,detail_json) VALUES(?,?,?,?,?,?)",
      (utc_now(), operator[:80], action, target_type, target_id,
       json.dumps(detail or {}, ensure_ascii=False, sort_keys=True)))


def dict_row(row):
    return dict(row) if row else None
