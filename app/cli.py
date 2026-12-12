"""Operator CLI: ``python -m app.cli <command>``. Data goes to stdout, logs to stderr."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from app import models as m
from app.backup import BackupError, prune, snapshot, timestamped_name, verify_database
from app.config import ConfigError, Settings, get_settings
from app.db import Database
from app.migrate import SchemaError, upgrade_database
from app.services import accounts, exports
from app.ui import ACCENTS


def err(msg: str) -> None:
    print(msg, file=sys.stderr)


def _settings(args=None) -> Settings:
    s = get_settings()
    s.validate_runtime()
    return s


def _db(settings: Settings, migrate: bool = True) -> Database:
    db = Database(settings)
    if migrate:
        upgrade_database(settings, db)
    return db


def cmd_check_config(args) -> int:
    s = _settings()
    err(f"OK env={s.app_env} base_host={s.base_host} allowed_emails={len(s.allowed_email_list)}")
    return 0


def cmd_migrate(args) -> int:
    s = _settings()
    db = Database(s)
    rev = upgrade_database(s, db)
    err(f"schema at revision {rev}")
    return 0


def cmd_provision(args) -> int:
    """Create the people allowed to sign in. Idempotent; never touches an existing binding."""
    s = _settings()
    emails = [e.lower() for e in (args.email or s.allowed_email_list)]
    names = args.name or []
    if not emails:
        err("No addresses: pass --email or set ALLOWED_EMAILS.")
        return 2
    allowed = set(s.allowed_email_list)
    if any(e not in allowed for e in emails):
        err("Every address must also be listed in ALLOWED_EMAILS.")
        return 2
    db = _db(s)
    palette = list(ACCENTS)
    with db.write() as sess:
        for i, email in enumerate(emails):
            existing = sess.scalar(select(m.User).where(m.User.email == email))
            if existing is not None:
                err(
                    f"exists: user #{existing.id} (binding: {'bound' if existing.sub else 'unbound'})"
                )
                continue
            name = names[i] if i < len(names) else email.split("@")[0].replace(".", " ").title()
            used = {u for (u,) in sess.execute(select(m.User.accent))}
            accent = next(a for a in palette if a not in used)
            sess.add(
                m.User(
                    email=email,
                    display_name=name,
                    initials=accounts.initials_of(name),
                    accent=accent,
                    timezone=s.app_timezone,
                )
            )
            err(f"created: {name}")
    return 0


def cmd_list_users(args) -> int:
    s = _settings()
    db = _db(s)
    with db.read() as sess:
        for u in sess.scalars(select(m.User).order_by(m.User.id)):
            print(f"{u.id}\t{u.email}\t{'bound' if u.sub else 'unbound'}\t{u.display_name}")
    return 0


def cmd_rebind(args) -> int:
    """Deliberately forget a person's (iss, sub); the next verified login binds anew."""
    s = _settings()
    db = _db(s)
    if not args.yes:
        err("Refusing without --yes. This lets the next valid login for that address take over.")
        return 2
    with db.write() as sess:
        u = sess.scalar(select(m.User).where(m.User.email == args.email.lower()))
        if u is None:
            err("No such user.")
            return 1
        u.iss = u.sub = None
        sess.add(m.AuditLog(user_id=u.id, action="identity.rebind", detail={"by": "operator-cli"}))
    err("binding cleared; the next verified login for this address will bind a new identity")
    return 0


def cmd_backup(args) -> int:
    s = _settings()
    db = _db(s, migrate=False)
    if args.to == "-":
        # Stream a verified snapshot to stdout (binary, no TTY): safe for `kubectl exec`.
        if sys.stdout.isatty():
            err("Refusing to write a binary snapshot to a terminal.")
            return 2
        tmp = Path(tempfile.gettempdir()) / timestamped_name("stream")
        try:
            report = snapshot(db.path, tmp)
            err(f"snapshot ok: {report.describe()}")
            with open(tmp, "rb") as fh:
                while chunk := fh.read(1 << 20):
                    sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
        except BackupError as exc:
            err(f"backup FAILED: {exc}")
            return 1
        finally:
            tmp.unlink(missing_ok=True)
        return 0
    dest = Path(args.to) if args.to else Path(db.path).parent / "backups" / timestamped_name()
    try:
        report = snapshot(db.path, dest)
    except BackupError as exc:
        err(f"backup FAILED: {exc}")
        return 1
    err(f"backup ok: {dest} ({dest.stat().st_size} bytes) {report.describe()}")
    if args.keep:
        removed = prune(dest.parent, "better-every-day", args.keep)
        err(f"pruned {removed} old backup(s), keeping {args.keep}")
    return 0


def cmd_verify(args) -> int:
    try:
        r = verify_database(args.file)
    except BackupError as exc:
        err(f"verify FAILED: {exc}")
        return 1
    err(("OK " if r.ok else "FAILED ") + r.describe())
    return 0 if r.ok else 1


def cmd_restore(args) -> int:
    """Offline restore into ``--db`` (default DATABASE_PATH). The app must be stopped."""
    # An explicit --db needs no application configuration: a maintenance pod has no secrets.
    target = Path(args.db) if args.db else Path(_settings().database_path)
    src = Path(args.file)
    try:
        report = verify_database(src)
    except BackupError as exc:
        err(f"restore refused: {exc}")
        return 1
    if not report.ok:
        err("restore refused: the backup failed verification")
        return 1
    if target.exists() and not args.force:
        err(f"restore refused: {target} exists. Use --force on a stopped app (it is replaced).")
        return 2
    for suffix in ("-wal", "-shm"):
        if Path(str(target) + suffix).exists() and not args.force:
            err("restore refused: stale -wal/-shm files exist; stop the app and use --force")
            return 2
    if target.exists():  # the database must not be in use
        try:
            conn = sqlite3.connect(target, timeout=1)
            conn.execute("BEGIN EXCLUSIVE")
            conn.rollback()
            conn.close()
        except sqlite3.OperationalError:
            err("restore refused: the database is in use. Stop the application first.")
            return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".restore.tmp")
    shutil_copy(src, tmp)
    check = verify_database(tmp)
    if not check.ok:
        tmp.unlink(missing_ok=True)
        err("restore FAILED: copy did not verify")
        return 1
    for suffix in ("-wal", "-shm"):  # never leave stale journal files next to a restored db
        Path(str(target) + suffix).unlink(missing_ok=True)
    os.replace(tmp, target)
    os.chmod(target, 0o600)
    err(f"restored {target}: {check.describe()}")
    return 0


def shutil_copy(src: Path, dst: Path) -> None:
    with open(src, "rb") as a, open(dst, "wb") as b:
        while chunk := a.read(1 << 20):
            b.write(chunk)
        b.flush()
        os.fsync(b.fileno())


def cmd_export(args) -> int:
    s = _settings()
    db = _db(s, migrate=False)
    with db.read() as sess:
        u = sess.scalar(select(m.User).where(m.User.email == args.email.lower()))
        if u is None:
            err("No such user.")
            return 1
        if args.format == "csv":
            sys.stdout.write(exports.habits_csv(sess, u.id))
        else:
            json.dump(exports.personal_json(sess, u.id), sys.stdout, ensure_ascii=False, indent=2)
            sys.stdout.write("\n")
    return 0


def cmd_seed_demo(args) -> int:
    s = _settings()
    if s.is_production:
        err("seed-demo is refused when APP_ENV=production.")
        return 3
    from app.demo import seed_demo

    db = _db(s)
    summary = seed_demo(db, s, weeks=args.weeks, years_of_data=args.years)
    err(summary)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-config", help="validate settings").set_defaults(fn=cmd_check_config)
    sub.add_parser("migrate", help="apply migrations (pre-upgrade backup first)").set_defaults(
        fn=cmd_migrate
    )
    pp = sub.add_parser("provision-users", help="create the people allowed to sign in")
    pp.add_argument("--email", action="append")
    pp.add_argument("--name", action="append")
    pp.set_defaults(fn=cmd_provision)
    sub.add_parser("list-users").set_defaults(fn=cmd_list_users)
    pr = sub.add_parser("rebind-user", help="clear a bound Access identity (deliberate)")
    pr.add_argument("--email", required=True)
    pr.add_argument("--yes", action="store_true")
    pr.set_defaults(fn=cmd_rebind)
    pb = sub.add_parser("backup", help="verified online snapshot (use --to - for stdout)")
    pb.add_argument("--to")
    pb.add_argument("--keep", type=int, default=0)
    pb.set_defaults(fn=cmd_backup)
    pv = sub.add_parser("verify", help="integrity_check + foreign_key_check of a file")
    pv.add_argument("file")
    pv.set_defaults(fn=cmd_verify)
    prs = sub.add_parser("restore", help="offline restore (application stopped)")
    prs.add_argument("file")
    prs.add_argument("--db")
    prs.add_argument("--force", action="store_true")
    prs.set_defaults(fn=cmd_restore)
    pe = sub.add_parser("export-user", help="owner-scoped export")
    pe.add_argument("--email", required=True)
    pe.add_argument("--format", choices=["json", "csv"], default="json")
    pe.set_defaults(fn=cmd_export)
    ps = sub.add_parser("seed-demo", help="development only: two demo identities and sample data")
    ps.add_argument("--weeks", type=int, default=26)
    ps.add_argument(
        "--years", type=float, default=0.0, help="override --weeks with N years (benchmark)"
    )
    ps.set_defaults(fn=cmd_seed_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    from app.logging_setup import configure_logging

    args = build_parser().parse_args(argv)
    try:
        configure_logging(os.environ.get("LOG_LEVEL", "WARNING"), stream=sys.stderr)
        return args.fn(args)
    except (ConfigError, SchemaError) as exc:
        err(f"error: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["UTC", "datetime", "main"]
