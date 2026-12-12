"""Consistent SQLite snapshots through the Online Backup API. Never copies a live file."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class IntegrityReport:
    ok: bool
    integrity: list[str]
    foreign_keys: int
    user_version: int
    alembic_revision: str | None
    tables: int

    def describe(self) -> str:
        return (
            f"integrity={'ok' if self.integrity == ['ok'] else self.integrity[:3]} "
            f"foreign_key_violations={self.foreign_keys} tables={self.tables} "
            f"revision={self.alembic_revision}"
        )


def verify_database(path: str | os.PathLike[str]) -> IntegrityReport:
    """Open read-only and run integrity_check and foreign_key_check."""
    uri = f"file:{Path(path).resolve()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=10)
    except sqlite3.Error as exc:  # pragma: no cover
        raise BackupError(f"cannot open database: {type(exc).__name__}") from exc
    try:
        integrity = [r[0] for r in conn.execute("PRAGMA integrity_check")]
        fk = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        tables = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()[0]
        try:
            rev = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        except sqlite3.OperationalError:
            rev = None
        uv = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"not a valid SQLite database: {type(exc).__name__}") from exc
    finally:
        conn.close()
    ok = integrity == ["ok"] and fk == 0
    return IntegrityReport(ok, integrity, fk, uv, rev[0] if rev else None, tables)


def snapshot(source_path: str, dest_path: str | os.PathLike[str]) -> IntegrityReport:
    """Back up ``source_path`` to ``dest_path`` atomically and verify the result.

    The snapshot is written to a temporary file in the destination directory, verified, then
    renamed. A failed or unverifiable snapshot leaves nothing behind and raises.
    """
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        src = sqlite3.connect(f"file:{Path(source_path).resolve()}?mode=ro", uri=True, timeout=30)
        try:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)  # Online Backup API: consistent even while writers are active
                dst.execute("PRAGMA journal_mode=DELETE")  # one self-contained file, no -wal
            finally:
                dst.close()
        finally:
            src.close()
        report = verify_database(tmp)
        if not report.ok:
            raise BackupError(f"snapshot failed verification: {report.describe()}")
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
        dfd = os.open(dest.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
        return report
    except BackupError:
        raise
    except (sqlite3.Error, OSError) as exc:
        raise BackupError(f"snapshot failed: {type(exc).__name__}") from exc
    finally:
        tmp.unlink(missing_ok=True)


def timestamped_name(prefix: str = "better-every-day") -> str:
    return f"{prefix}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.sqlite3"


def prune(directory: Path, prefix: str, keep: int) -> int:
    files = sorted(directory.glob(f"{prefix}-*.sqlite3"))
    removed = 0
    for f in files[:-keep] if keep > 0 else []:
        f.unlink(missing_ok=True)
        removed += 1
    return removed
