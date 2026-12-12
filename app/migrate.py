"""Controlled startup migrations: one process, one time, backup first, fail when incompatible."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.backup import BackupError, prune, snapshot, timestamped_name
from app.config import Settings
from app.db import Database
from app.logging_setup import log_event

ROOT = Path(__file__).resolve().parent.parent


class SchemaError(RuntimeError):
    pass


def _config(db: Database) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def head_revision(db: Database) -> str:
    head = ScriptDirectory.from_config(_config(db)).get_current_head()
    assert head is not None
    return head


def known_revisions(db: Database) -> set[str]:
    return {s.revision for s in ScriptDirectory.from_config(_config(db)).walk_revisions()}


def current_revision(db: Database) -> str | None:
    with db.read() as s:
        conn = s.connection()
        has_alembic = conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
        ).fetchone()
        if not has_alembic:
            n = conn.exec_driver_sql(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
            if n:
                raise SchemaError("database has tables but no migration history")
            return None
        row = conn.exec_driver_sql("SELECT version_num FROM alembic_version").fetchone()
        return row[0] if row else None


def schema_compatible(db: Database) -> bool:
    try:
        return current_revision(db) == head_revision(db)
    except Exception:  # noqa: BLE001 - readiness reports "not ready", never raises
        return False


def upgrade_database(settings: Settings, db: Database) -> str:
    """Bring the schema to head. Returns the resulting revision.

    * fresh database: create everything
    * older known revision: write and verify a snapshot first; abort the upgrade if that fails
    * unknown or newer revision: refuse to start (an old image must not run on a new schema)
    """
    head = head_revision(db)
    current = current_revision(db)
    if current == head:
        return head
    if current is not None and current not in known_revisions(db):
        raise SchemaError("database schema is newer than or unrelated to this application")
    if current is not None and db.path != ":memory:":
        backup_dir = Path(db.path).parent / "backups"
        dest = backup_dir / timestamped_name("pre-upgrade")
        try:
            report = snapshot(db.path, dest)
        except BackupError as exc:
            raise SchemaError("pre-upgrade backup failed; migration aborted") from exc
        log_event("pre_upgrade_backup_ok", outcome="ok", check=report.describe())
        prune(backup_dir, "pre-upgrade", keep=5)
    cfg = _config(db)
    with db.write_engine.connect() as conn:
        cfg.attributes["connection"] = conn
        log_event("migration_start", from_revision=str(current), to_revision=head)
        command.upgrade(cfg, "head")
        conn.commit()
    log_event("migration_done", outcome="ok", to_revision=head)
    return head


def raw_revision(path: str) -> str | None:
    """Revision of a database file without opening it through the application engines."""
    conn = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        return row[0] if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
