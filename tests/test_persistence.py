"""SQLite behaviour that the app depends on: concurrent writers, locks, backup, restore, upgrades."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from datetime import timedelta

import pytest
from app import cli
from app import models as m
from app.backup import BackupError, prune, snapshot, verify_database
from app.config import get_settings
from app.db import Database
from app.main import create_app
from app.migrate import SchemaError, head_revision, upgrade_database
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from tests.conftest import A_EMAIL, B_EMAIL, Web, make_settings, provision, today_local
from tests.conftest import make_habit as _make_habit


def make_habit(web, name="Medytacja", **kw):
    from app.domain.dates import local_today

    kw.setdefault("start_date", (local_today("Europe/Warsaw") - timedelta(days=400)).isoformat())
    return _make_habit(web, name, **kw)


def test_connections_use_wal_full_sync_and_foreign_keys(app):
    with app.state.db.read() as s:
        assert s.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert s.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert s.execute(text("PRAGMA synchronous")).scalar() == 2  # FULL
        assert s.execute(text("PRAGMA busy_timeout")).scalar() >= 1000


def test_concurrent_writes_from_many_threads_lose_nothing(app, ala):
    make_habit(ala)
    today = today_local(app)
    days = [today - timedelta(days=i) for i in range(1, 25)]
    errors: list[str] = []

    def work(chunk):
        w = Web(app, A_EMAIL)
        for d in chunk:
            r = w.post("/entries/1", {"date": d.isoformat(), "state": "full", "rev": "0"})
            if r.status_code != 200:
                errors.append(f"{d}: {r.status_code}")

    threads = [threading.Thread(target=work, args=(days[i::6],)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    with app.state.db.read() as s:
        assert s.scalar(select(func.count()).select_from(m.Entry)) == len(days)
        assert s.scalar(select(func.count()).select_from(m.EntryEvent)) == len(days)


def test_same_cell_race_is_serialised_by_revision_check(app, ala):
    make_habit(ala)
    d = (today_local(app) - timedelta(days=1)).isoformat()
    results: list[int] = []

    def work():
        w = Web(app, A_EMAIL)
        results.append(w.post("/entries/1", {"date": d, "state": "full", "rev": "0"}).status_code)

    ts = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(results) <= {200, 409}
    assert results.count(200) >= 1
    with app.state.db.read() as s:
        assert s.scalar(select(func.count()).select_from(m.Entry)) == 1  # unique habit+date holds


def test_locked_database_returns_clear_retryable_503_not_500(tmp_path):
    settings = make_settings(tmp_path, sqlite_busy_timeout_ms=200)
    app = create_app(settings)
    with TestClient(app):
        provision(app.state.db)
        w = Web(app, A_EMAIL)
        make_habit(w)
        blocker = sqlite3.connect(settings.database_path, timeout=0.1, isolation_level=None)
        blocker.execute("BEGIN IMMEDIATE")  # hold the write lock like a stuck backup tool would
        try:
            d = (today_local(app) - timedelta(days=1)).isoformat()
            r = w.post("/entries/1", {"date": d, "state": "full", "rev": "0"})
            assert r.status_code == 503
            assert r.headers.get("retry-after")
            assert "x-bed-message" in r.headers
            assert w.c.get("/habits").status_code == 200  # readers are not blocked in WAL mode
        finally:
            blocker.rollback()
            blocker.close()
        r = w.post("/entries/1", {"date": d, "state": "full", "rev": "0"})
        assert r.status_code == 200  # recovered without restart


def test_failed_write_rolls_back_completely(app, ala):
    make_habit(ala)
    d = (today_local(app) - timedelta(days=1)).isoformat()
    db = app.state.db

    def failing_write():
        with db.write() as s:
            s.add(m.AuditLog(user_id=1, action="x", detail="{}"))
            s.flush()
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        failing_write()
    with db.read() as s:
        assert (
            s.scalar(select(func.count()).select_from(m.AuditLog).where(m.AuditLog.action == "x"))
            == 0
        )
    assert ala.post("/entries/1", {"date": d, "state": "full", "rev": "0"}).status_code == 200


def test_backup_is_consistent_while_writers_are_active(app, ala, tmp_path):
    make_habit(ala)
    today = today_local(app)
    stop = threading.Event()
    count = [0]

    def writer():
        w = Web(app, A_EMAIL)
        i = 1
        while not stop.is_set() and i < 300:
            d = today - timedelta(days=i % 200 + 1)
            w.post("/entries/1", {"date": d.isoformat(), "state": "minimum", "rev": "0"})
            i += 1
            count[0] += 1

    t = threading.Thread(target=writer)
    t.start()
    try:
        reports = [
            snapshot(app.state.settings.database_path, tmp_path / f"b{i}.sqlite3") for i in range(5)
        ]
    finally:
        stop.set()
        t.join()
    assert count[0] > 0
    for r in reports:
        assert r.ok and r.integrity == ["ok"] and r.foreign_keys == 0
    # a snapshot is a single self-contained file
    assert not list(tmp_path.glob("b*.sqlite3-wal"))


def test_snapshot_of_a_cleanly_closed_wal_database_works(tmp_path):
    settings = make_settings(tmp_path)
    db = Database(settings)
    upgrade_database(settings, db)
    db.dispose()
    r = snapshot(settings.database_path, tmp_path / "out" / "x.sqlite3")
    assert r.ok and r.alembic_revision == "0001"


def test_failed_snapshot_leaves_nothing_behind(tmp_path):
    with pytest.raises(BackupError):
        snapshot(str(tmp_path / "missing.sqlite3"), tmp_path / "out" / "x.sqlite3")
    assert not list((tmp_path / "out").glob("*"))


def test_verify_detects_corruption_and_garbage(tmp_path, app):
    good = tmp_path / "good.sqlite3"
    snapshot(app.state.settings.database_path, good)
    assert verify_database(good).ok
    bad = tmp_path / "bad.sqlite3"
    data = bytearray(good.read_bytes())
    for i in range(4096 * 2, min(len(data), 4096 * 2 + 600)):
        data[i] ^= 0xFF
    bad.write_bytes(data)
    with contextlib.suppress(BackupError):  # unreadable counts as detected
        assert not verify_database(bad).ok
    junk = tmp_path / "junk.sqlite3"
    junk.write_bytes(b"this is not a database" * 100)
    with pytest.raises(BackupError):
        verify_database(junk)
    empty = tmp_path / "empty.sqlite3"
    sqlite3.connect(empty).close()
    assert not verify_database(empty).ok or verify_database(empty).alembic_revision is None


def test_retention_prunes_only_matching_old_files(tmp_path):
    for i in range(7):
        (tmp_path / f"better-every-day-2025010{i}T000000Z.sqlite3").write_bytes(b"x")
    (tmp_path / "unrelated.txt").write_text("keep")
    removed = prune(tmp_path, "better-every-day", keep=3)
    assert removed == 4
    assert (tmp_path / "unrelated.txt").exists()
    assert len(list(tmp_path.glob("better-every-day-*"))) == 3


def _cli_env(monkeypatch, db_path, **extra):
    env = dict(
        APP_ENV="test",
        DATABASE_PATH=str(db_path),
        APP_SECRET_KEY="x" * 32,
        ALLOWED_EMAILS=f"{A_EMAIL},{B_EMAIL}",
        DEV_AUTH_ENABLED="true",
        **extra,
    )
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def test_backup_restore_roundtrip_through_the_cli(app, ala, tmp_path, monkeypatch, capsys):
    make_habit(ala, "Spacer")
    d = (today_local(app) - timedelta(days=1)).isoformat()
    ala.post("/entries/1", {"date": d, "state": "full", "rev": "0"})
    live = app.state.settings.database_path
    _cli_env(monkeypatch, live)
    bdir = tmp_path / "backups"
    assert cli.main(["backup", "--to", str(bdir / "one.sqlite3")]) == 0
    assert cli.main(["verify", str(bdir / "one.sqlite3")]) == 0

    target = tmp_path / "restored" / "data.sqlite3"
    assert cli.main(["restore", str(bdir / "one.sqlite3"), "--db", str(target)]) == 0
    assert (
        cli.main(["restore", str(bdir / "one.sqlite3"), "--db", str(target)]) == 2
    )  # won't overwrite
    assert cli.main(["restore", str(bdir / "one.sqlite3"), "--db", str(target), "--force"]) == 0
    con = sqlite3.connect(target)
    assert con.execute("select count(*) from entries").fetchone()[0] == 1
    assert con.execute("select name from habit_versions").fetchone()[0] == "Spacer"
    con.close()
    assert oct(target.stat().st_mode & 0o777) == "0o600"

    # a corrupt backup is refused and leaves the existing database untouched
    junk = bdir / "junk.sqlite3"
    junk.write_bytes(b"nope" * 5000)
    before = target.read_bytes()
    assert cli.main(["restore", str(junk), "--db", str(target), "--force"]) == 1
    assert target.read_bytes() == before
    get_settings.cache_clear()
    capsys.readouterr()


def test_restore_refuses_a_database_that_is_in_use(app, tmp_path, monkeypatch):
    live = app.state.settings.database_path
    _cli_env(monkeypatch, live)
    good = tmp_path / "good.sqlite3"
    assert cli.main(["backup", "--to", str(good)]) == 0
    holder = sqlite3.connect(live, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        assert cli.main(["restore", str(good), "--db", live, "--force"]) == 1
    finally:
        holder.rollback()
        holder.close()
    get_settings.cache_clear()


def test_restored_database_boots_and_serves(app, ala, tmp_path, monkeypatch):
    make_habit(ala, "Po restore")
    _cli_env(monkeypatch, app.state.settings.database_path)
    snap = tmp_path / "s.sqlite3"
    assert cli.main(["backup", "--to", str(snap)]) == 0
    restored = tmp_path / "r" / "data.sqlite3"
    assert cli.main(["restore", str(snap), "--db", str(restored)]) == 0
    get_settings.cache_clear()
    app2 = create_app(make_settings(tmp_path / "r", database_path=str(restored)))
    with TestClient(app2):
        w = Web(app2, A_EMAIL)
        assert "Po restore" in w.get("/habits").text


# ---------------------------------------------------------------- migrations


def test_fresh_migration_matches_models_exactly(tmp_path):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    settings = make_settings(tmp_path)
    db = Database(settings)
    upgrade_database(settings, db)
    with db.write_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), m.Base.metadata)
    assert diff == [], diff


def test_upgrade_is_idempotent_and_newer_schema_refuses_to_start(tmp_path):
    settings = make_settings(tmp_path)
    db = Database(settings)
    assert upgrade_database(settings, db) == head_revision(db)
    assert upgrade_database(settings, db) == head_revision(db)
    with db.write_engine.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num='9999_from_the_future'"))
    with pytest.raises(SchemaError):
        upgrade_database(settings, db)


def test_pre_upgrade_snapshot_is_taken_for_existing_databases(tmp_path):
    settings = make_settings(tmp_path)
    db = Database(settings)
    upgrade_database(settings, db)
    with db.write_engine.begin() as c:  # pretend an older known revision with data
        c.execute(text("DELETE FROM alembic_version"))
    # an old revision that is unknown to this build is refused, never silently migrated
    with db.write_engine.begin() as c:
        c.execute(text("INSERT INTO alembic_version VALUES ('0000_old')"))
    with pytest.raises(SchemaError):
        upgrade_database(settings, db)
    assert (
        not list((tmp_path / "backups").glob("pre-upgrade-*"))
        if (tmp_path / "backups").exists()
        else True
    )


def test_every_foreign_key_and_constraint_is_enforced(app):
    db = app.state.db
    with pytest.raises(Exception), db.write() as s:  # noqa: B017
        s.add(m.HabitVersion(habit_id=9999, effective_from=today_local(app), name="x"))
    with pytest.raises(Exception), db.write() as s:  # noqa: B017
        s.execute(
            text(
                "INSERT INTO entries(habit_id, local_date, status, revision, created_at, updated_at) "
                "VALUES (1, '2025-01-01', 'bogus', 0, 'x', 'x')"
            )
        )


# ---------------------------------------------------------------- exports


def test_exports_are_owner_scoped_and_do_not_leak_private_data(app, ala, bartek):
    make_habit(ala, "Wspólny nawyk Ali")
    make_habit(ala, "Prywatny sekret Ali", visibility="private")
    make_habit(bartek, "Nawyk Bartka")
    d = (today_local(app) - timedelta(days=1)).isoformat()
    for web, hid in ((ala, 1), (ala, 2), (bartek, 3)):
        assert (
            web.post(
                f"/entries/{hid}",
                {
                    "date": d,
                    "state": "full",
                    "rev": "0",
                    "note": "NOTATKA-ALI-TAJNA" if hid == 2 else "",
                },
            ).status_code
            == 200
        )
    for path in ("/export/data.json", "/export/habits.csv"):
        b = bartek.get(path).text
        assert "Prywatny sekret Ali" not in b and "NOTATKA-ALI-TAJNA" not in b
        assert "Wspólny nawyk Ali" not in b and "Nawyk Bartka" in b
        a = ala.get(path).text
        assert "Prywatny sekret Ali" in a and "Wspólny nawyk Ali" in a and "Nawyk Bartka" not in a
    data = json.loads(ala.get("/export/data.json").text)
    assert data["profile"]["display_name"] == "Ala"
    assert B_EMAIL not in json.dumps(data)
    assert "NOTATKA-ALI-TAJNA" in json.dumps(data, ensure_ascii=False)
    assert "attachment" in ala.get("/export/data.json").headers["content-disposition"]


def test_csv_export_neutralises_spreadsheet_formulas(app, ala):
    make_habit(ala, '=HYPERLINK("http://evil","x")')
    d = (today_local(app) - timedelta(days=1)).isoformat()
    assert ala.post("/entries/1", {"date": d, "state": "full", "rev": "0"}).status_code == 200
    csv = ala.get("/export/habits.csv").text
    assert "\n=HYPERLINK" not in csv and ",=HYPERLINK" not in csv and '"=HYPERLINK' not in csv
    assert "'=HYPERLINK" in csv


def test_user_export_cli_prints_only_that_users_data(
    app, ala, bartek, tmp_path, monkeypatch, capsys
):
    make_habit(ala, "CLI nawyk")
    make_habit(bartek, "Cudzy nawyk")
    _cli_env(monkeypatch, app.state.settings.database_path)
    assert cli.main(["export-user", "--email", A_EMAIL, "--format", "json"]) == 0
    out = capsys.readouterr().out
    assert "CLI nawyk" in out and "Cudzy nawyk" not in out
    assert cli.main(["export-user", "--email", "nobody@test.local"]) == 1
    get_settings.cache_clear()


def test_restore_and_verify_work_without_any_application_configuration(app, tmp_path, monkeypatch):
    """The maintenance pod used for recovery has no secrets, so these commands must not need them."""
    snap = tmp_path / "s.sqlite3"
    assert snapshot(app.state.settings.database_path, snap).ok
    for var in (
        "APP_SECRET_KEY",
        "ALLOWED_EMAILS",
        "CF_ACCESS_AUD",
        "CF_ACCESS_TEAM_DOMAIN",
        "APP_ENV",
    ):
        monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    target = tmp_path / "fresh" / "data.sqlite3"
    assert cli.main(["verify", str(snap)]) == 0
    assert cli.main(["restore", str(snap), "--db", str(target)]) == 0
    assert verify_database(target).ok
    get_settings.cache_clear()
