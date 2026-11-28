"""Unit tests for SQLite session, WAL mode pragmas, and BEGIN IMMEDIATE transaction execution."""

import sqlite3
from pathlib import Path
import pytest
from sqlalchemy import text

from app.db.session import get_sqlite_engine, raw_immediate_connection


def test_sqlite_wal_pragmas_enabled(tmp_path: Path):
    db_file = tmp_path / "test_wal.db"
    engine = get_sqlite_engine(f"sqlite:///{db_file}")

    with engine.connect() as conn:
        journal_mode = conn.execute(text("PRAGMA journal_mode;")).scalar()
        busy_timeout = conn.execute(text("PRAGMA busy_timeout;")).scalar()
        foreign_keys = conn.execute(text("PRAGMA foreign_keys;")).scalar()

        assert journal_mode.upper() == "WAL"
        assert busy_timeout == 30000
        assert foreign_keys == 1


def test_raw_immediate_connection_transaction(tmp_path: Path):
    db_file = tmp_path / "test_immediate.db"

    # Setup a table with committed data
    with raw_immediate_connection(db_file) as conn:
        conn.execute("CREATE TABLE counter (id INTEGER PRIMARY KEY, val INTEGER);")
        conn.execute("INSERT INTO counter (id, val) VALUES (1, 100);")
        conn.execute("COMMIT;")

    # Test explicit commit of update
    with raw_immediate_connection(db_file) as conn:
        conn.execute("UPDATE counter SET val = val + 1 WHERE id = 1;")
        conn.execute("COMMIT;")

    # Verify updated
    with raw_immediate_connection(db_file) as conn:
        cur = conn.execute("SELECT val FROM counter WHERE id = 1;")
        assert cur.fetchone()[0] == 101
        conn.execute("COMMIT;")

    # Test explicit ROLLBACK
    with raw_immediate_connection(db_file) as conn:
        conn.execute("UPDATE counter SET val = 999 WHERE id = 1;")
        conn.execute("ROLLBACK;")

    # Verify rollback held
    with raw_immediate_connection(db_file) as conn:
        cur = conn.execute("SELECT val FROM counter WHERE id = 1;")
        assert cur.fetchone()[0] == 101
        conn.execute("COMMIT;")
