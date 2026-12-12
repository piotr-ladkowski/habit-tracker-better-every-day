"""SQLite engines.

Two engines share one file: a *read* engine (deferred transactions, many concurrent
readers in WAL mode) and a *write* engine that starts every transaction with
``BEGIN IMMEDIATE`` so a writer either gets the lock (waiting up to the busy timeout) or
fails cleanly. A deferred read-then-write upgrade can otherwise fail instantly with
``database is locked`` under WAL, regardless of the busy timeout.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.types import DateTime, TypeDecorator

from app.config import Settings


class UTCDateTime(TypeDecorator):
    """Timestamps are stored as naive UTC and always returned as aware UTC datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime is not allowed; use timezone-aware UTC")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value is not None else None


def utcnow() -> datetime:
    return datetime.now(UTC)


class Database:
    def __init__(self, settings: Settings, path: str | None = None) -> None:
        self.path = path or settings.database_path
        self._busy_ms = settings.sqlite_busy_timeout_ms
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.read_engine = self._make_engine(immediate=False)
        self.write_engine = self._make_engine(immediate=True)
        self._read = sessionmaker(self.read_engine, expire_on_commit=False)
        self._write = sessionmaker(self.write_engine, expire_on_commit=False)

    def _make_engine(self, *, immediate: bool) -> Engine:
        engine = create_engine(
            f"sqlite:///{self.path}",
            connect_args={"check_same_thread": False, "timeout": self._busy_ms / 1000},
            pool_pre_ping=False,
        )
        busy = self._busy_ms

        @event.listens_for(engine, "connect")
        def _on_connect(dbapi_conn: sqlite3.Connection, _rec) -> None:
            dbapi_conn.isolation_level = None  # we control BEGIN ourselves
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute(f"PRAGMA busy_timeout={int(busy)}")
            if self.path != ":memory:":
                cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=FULL")
            cur.close()

        @event.listens_for(engine, "begin")
        def _on_begin(conn) -> None:
            conn.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")

        return engine

    @contextmanager
    def read(self) -> Iterator[Session]:
        # Closing releases the connection (ending the read transaction) but, unlike an explicit
        # rollback(), keeps loaded attributes usable by templates after the block.
        with self._read() as s:
            yield s

    @contextmanager
    def write(self) -> Iterator[Session]:
        """Short write transaction: commits on success, rolls back on any exception."""
        with self._write() as s:
            try:
                yield s
                s.commit()
            except BaseException:
                s.rollback()
                raise

    def check(self) -> None:
        with self.read() as s:
            s.connection().exec_driver_sql("SELECT 1").fetchone()

    def dispose(self) -> None:
        self.read_engine.dispose()
        self.write_engine.dispose()


def sqlite_url_path(path: str) -> str:
    return path
