"""SQLite Database engine and session configuration with WAL mode and BEGIN IMMEDIATE support."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Generator
from urllib.parse import unquote
import sqlite3

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker

Base = declarative_base()

DEFAULT_DB_PATH = Path(__file__).parent.parent.parent / "skynet.db"
DEFAULT_DB_URL = f"sqlite:///{DEFAULT_DB_PATH}"


def resolve_db_path(db_url: Optional[str | Path] = None) -> Path:
    """Resolve sqlite file path from DATABASE_URL, custom file path, or default."""
    if db_url:
        s = unquote(str(db_url))
        if s.startswith("sqlite:///"):
            return Path(s.replace("sqlite:///", "")).resolve()
        return Path(s).resolve()
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        s = unquote(str(env_url))
        if s.startswith("sqlite:///"):
            return Path(s.replace("sqlite:///", "")).resolve()
        return Path(s).resolve()
    return DEFAULT_DB_PATH.resolve()


def get_sqlite_engine(db_url: str = DEFAULT_DB_URL) -> Engine:
    """
    Create a SQLAlchemy engine configured for SQLite WAL mode and concurrency safety.
    """
    engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False},
        pool_pre_ping=True,
    )

    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=30000;")  # 30 seconds wait
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.close()

    return engine


engine = get_sqlite_engine(os.getenv("DATABASE_URL", DEFAULT_DB_URL))
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def raw_immediate_connection(db_path: Optional[str | Path] = None) -> Generator[sqlite3.Connection, None, None]:
    """
    Context manager providing a raw SQLite connection with autocommit disabled
    and auto-executing BEGIN IMMEDIATE transaction management for atomic apply operations.
    Rolls back automatically on exception.
    """
    actual_path = Path(db_path) if db_path else resolve_db_path()
    conn = sqlite3.connect(
        str(actual_path),
        timeout=30.0,
        check_same_thread=False,
        isolation_level=None,  # Explicit transaction control
    )
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        raise
    finally:
        conn.close()
