"""Quit habits, habit icons and links, the guide, the favicon, and the additive 0002 migration."""

from __future__ import annotations

import pytest
from app import models as m
from app.icons import normalize
from sqlalchemy import select

from tests.conftest import make_habit, make_settings, today_local


def hid(app, name):
    with app.state.db.read() as s:
        return s.scalar(select(m.HabitVersion.habit_id).where(m.HabitVersion.name == name))


def test_quit_habit_logs_clean_days_and_slips(app, ala):
    make_habit(
        ala,
        "Bez snusa",
        kind="quit",
        minimum_text="Najwyżej 1",
        full_text="Zero",
        icon="l:cigarette-off",
    )
    h = hid(app, "Bez snusa")
    page = ala.get("/").text
    assert "Czysto" in page and "Wpadka" in page and "Ograniczone" in page
    assert "dzień 1 bez zapisanej wpadki" in page
    day = today_local(app).isoformat()
    r = ala.post(f"/entries/{h}", {"date": day, "state": "missed", "rev": 0})
    assert r.status_code == 200 and "wpadka tego dnia" in r.text
    r = ala.post(f"/entries/{h}", {"date": day, "state": "full", "rev": 1})
    assert "Czysto" in r.text


def test_quit_habit_cannot_use_a_weekly_quota(app, ala):
    r = ala.post(
        "/habits",
        {"name": "Bez alkoholu", "kind": "quit", "schedule": "weekly", "target_n": "3"},
        htmx=False,
    )
    assert r.status_code == 422 and "codziennie albo w wybrane dni" in r.text


def test_habit_link_is_normalised_and_shown_on_today(app, ala):
    make_habit(ala, link_url="www.youtube.com/watch?v=xyz", link_label="Medytacja 10 min")
    page = ala.get("/").text
    assert 'href="https://www.youtube.com/watch?v=xyz"' in page and "Medytacja 10 min" in page
    assert 'rel="noopener noreferrer nofollow"' in page
    r = ala.post("/habits", {"name": "Zły", "link_url": "javascript:alert(1)"}, htmx=False)
    assert r.status_code == 422


@pytest.mark.parametrize(
    ("choice", "custom", "expected"),
    [
        ("", "", ""),
        ("l:dumbbell", "", "l:dumbbell"),
        ("l:not-an-icon", "", None),
        ("e:🧘", "", "e:🧘"),
        ("l:dumbbell", "🏊", "e:🏊"),
        ("", "👨‍👩‍👧", "e:👨‍👩‍👧"),
        ("", "🇵🇱", "e:🇵🇱"),
        ("", "abc", None),
        ("", "<b>", None),
        ("e:x", "", None),
    ],
)
def test_icon_values_are_validated(choice, custom, expected):
    assert normalize(choice, custom) == expected


def test_habit_icon_is_rendered_from_the_sprite(app, ala):
    make_habit(ala, icon="l:dumbbell")
    page = ala.get("/habits").text
    assert '<use href="#i-dumbbell"/>' in page and 'id="i-dumbbell"' in page


def test_favicon_manifest_and_guide(app, ala):
    r = ala.get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"] == "image/x-icon"
    assert r.content[:4] == b"\x00\x00\x01\x00"
    page = ala.get("/").text
    assert 'rel="manifest"' in page and 'rel="icon"' in page
    assert ala.get("/static/manifest.json").json()["short_name"] == "Nawyki"
    guide = ala.get("/guide")
    assert guide.status_code == 200 and "Nigdy dwa razy z rzędu" in guide.text


def test_upgrade_from_0001_keeps_every_row_and_defaults_the_new_columns(tmp_path):
    """A populated 0001 database (foreign keys on, rows referencing habits) upgrades in place."""
    from alembic import command
    from app.db import Database
    from app.migrate import _config

    settings = make_settings(tmp_path)
    db = Database(settings)
    cfg = _config(db)
    with db.write_engine.begin() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0001")
        sql = conn.exec_driver_sql
        sql(
            "INSERT INTO users (id, email, display_name, initials, accent, timezone, theme,"
            " week_start, share_scores, created_at) VALUES"
            " (1,'a@t.l','A','A','blue','UTC','system',0,1,'2026-01-01'),"
            " (2,'b@t.l','B','B','teal','UTC','system',0,1,'2026-01-01')"
        )
        sql(
            "INSERT INTO habits (id, user_id, template_key, created_at) VALUES"
            " (1, 1, 'meditation', '2026-01-01'), (2, 2, NULL, '2026-01-01')"
        )
        for vid, h in ((1, 1), (2, 2)):
            sql(
                "INSERT INTO habit_versions (id, habit_id, effective_from, created_at, name,"
                " description, category, stage, weight, schedule, weekdays, target_n, min_credit,"
                " active, minimum_text, full_text, identity, motivation, trigger, context,"
                " obstacle, fallback, visibility) VALUES"
                f" ({vid}, {h}, '2026-01-01', '2026-01-01', 'N{h}', '', '', 'building', 3,"
                " 'daily', 0, 1, 0.5, 1, '', '', '', '', '', '', '', '', 'shared')"
            )
        sql(
            "INSERT INTO entries (habit_id, user_id, local_date, state, version_id, note,"
            " note_shared, revision, created_at, updated_at) VALUES"
            " (1, 1, '2026-01-02', 'full', 1, 'prywatna notatka', 0, 1, '2026-01-02', '2026-01-02'),"
            " (2, 2, '2026-01-02', 'missed', 2, NULL, 0, 1, '2026-01-02', '2026-01-02')"
        )
        tables = [
            r[0]
            for r in sql(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        before = {t: sql(f"SELECT count(*) FROM {t}").scalar() for t in tables}  # noqa: S608
        command.upgrade(cfg, "0002")
        after = {t: sql(f"SELECT count(*) FROM {t}").scalar() for t in tables}  # noqa: S608
        assert before == after
        assert sql("SELECT kind, icon, link_url, link_label FROM habits").fetchall() == [
            ("build", "", "", ""),
            ("build", "", "", ""),
        ]
        assert sql("SELECT note FROM entries WHERE habit_id = 1").scalar() == "prywatna notatka"
        assert sql("PRAGMA foreign_key_check").fetchall() == []
        assert sql("PRAGMA integrity_check").scalar() == "ok"
