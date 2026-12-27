"""Consistent SQLite snapshots; restoration always targets a new file."""
from contextlib import closing
import argparse
import sqlite3
from pathlib import Path
import os

REQUIRED = {'datasets', 'parameter_versions', 'forecast_runs', 'forecast_points',
            'audit_events', 'users', 'sessions', 'reviews'}


def validate(conn):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not REQUIRED <= tables:
        raise ValueError('Not a Qinghe application database')
    if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise ValueError('SQLite integrity check failed')
    if conn.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise ValueError('Foreign key check failed')


def copy_database(source, destination, restore=False):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Never overwrite a database or a leftover journal, even on restore.
    if any(Path(str(destination) + suffix).exists() for suffix in ('', '-wal', '-shm', '-journal')):
        raise FileExistsError(destination)
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=10)) as src:
            with closing(sqlite3.connect(destination, timeout=10)) as dst:
                src.backup(dst)
                validate(dst)
                if restore:
                    dst.execute('DELETE FROM sessions')
                    dst.commit()
                dst.execute('PRAGMA journal_mode=DELETE')
                validate(dst)
    except BaseException:
        for suffix in ('', '-wal', '-shm', '-journal'):
            Path(str(destination) + suffix).unlink(missing_ok=True)
        raise
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['backup', 'restore'])
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    path = copy_database(args.source, args.destination, restore=args.operation == 'restore')
    print(f'{args.operation}: PASS - {path}')


if __name__ == '__main__':
    main()
