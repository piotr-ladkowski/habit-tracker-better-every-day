from __future__ import annotations

import re
from datetime import timedelta

from app import models as m
from sqlalchemy import select

from tests.conftest import make_habit, today_local


def habit_id(app, name="Medytacja"):
    with app.state.db.read() as s:
        return s.scalar(select(m.HabitVersion.habit_id).where(m.HabitVersion.name == name))


def test_empty_today_invites_first_habit(ala):
    r = ala.get("/")
    assert r.status_code == 200
    assert "Dodaj pierwszy nawyk" in r.text
    assert r.headers["cache-control"] == "private, no-store"


def test_create_habit_and_log_full_with_one_tap(app, ala):
    make_habit(ala)
    hid = habit_id(app)
    page = ala.get("/")
    assert (
        "Medytacja" in page.text
        and "Minimum: 1 minuta" in page.text
        and "Cel: 15 minut" in page.text
    )
    day = today_local(app).isoformat()
    r = ala.post(f"/entries/{hid}", {"date": day, "state": "full", "rev": 0})
    assert r.status_code == 200 and r.headers["x-bed-fragment"] == "1"
    assert "Zapisano." in r.text and 'id="today-summary"' in r.text
    assert "1 z 1" in r.text


def test_double_tap_is_idempotent(app, ala):
    make_habit(ala)
    hid = habit_id(app)
    day = today_local(app).isoformat()
    ala.post(f"/entries/{hid}", {"date": day, "state": "full", "rev": 0})
    r = ala.post(f"/entries/{hid}", {"date": day, "state": "full", "rev": 0})
    assert r.status_code == 200 and "Już zapisane." in r.text
    with app.state.db.read() as s:
        assert len(s.scalars(select(m.Entry)).all()) == 1
        assert len(s.scalars(select(m.EntryEvent)).all()) == 1


def test_change_then_undo_keeps_history(app, ala):
    make_habit(ala)
    hid = habit_id(app)
    day = today_local(app).isoformat()
    ala.post(f"/entries/{hid}", {"date": day, "state": "minimum", "rev": 0})
    r = ala.post(f"/entries/{hid}", {"date": day, "state": "full", "rev": 1})
    assert r.status_code == 200
    r = ala.post(f"/entries/{hid}/undo", {"date": day, "rev": 2})
    assert "Cofnięto." in r.text
    with app.state.db.read() as s:
        assert s.scalars(select(m.Entry)).all() == []
        ev = [
            (e.old_state, e.new_state)
            for e in s.scalars(select(m.EntryEvent).order_by(m.EntryEvent.id))
        ]
    assert ev == [(None, "minimum"), ("minimum", "full"), ("full", None)]


def test_stale_tab_cannot_overwrite_newer_edit(app, ala):
    make_habit(ala)
    hid = habit_id(app)
    day = today_local(app).isoformat()
    ala.post(f"/entries/{hid}", {"date": day, "state": "minimum", "rev": 0})
    ala.post(f"/entries/{hid}", {"date": day, "state": "full", "rev": 1})  # other tab
    r = ala.post(f"/entries/{hid}", {"date": day, "state": "missed", "rev": 1})  # stale tab
    assert r.status_code == 409
    assert r.headers["x-bed-fragment"] == "1"
    assert "zmienił się" in r.text
    with app.state.db.read() as s:
        assert s.scalars(select(m.Entry)).one().state == "full"


def test_future_dates_are_rejected_by_the_server(app, ala):
    make_habit(ala)
    hid = habit_id(app)
    tomorrow = (today_local(app) + timedelta(days=1)).isoformat()
    r = ala.post(f"/entries/{hid}", {"date": tomorrow, "state": "full", "rev": 0})
    assert r.status_code == 400
    assert "przyszłej" in r.text


def test_past_entry_is_correctable_and_uses_version_of_that_day(app, ala):
    make_habit(ala)
    hid = habit_id(app)
    past = (today_local(app) - timedelta(days=1)).isoformat()
    # the habit starts today, so yesterday has no applicable version
    r = ala.post(f"/entries/{hid}", {"date": past, "state": "full", "rev": 0})
    assert r.status_code == 400 and "nie był aktywny" in r.text


def test_other_users_habit_is_invisible(app, ala, bartek):
    make_habit(ala)
    hid = habit_id(app)
    day = today_local(app).isoformat()
    r = bartek.post(f"/entries/{hid}", {"date": day, "state": "full", "rev": 0})
    assert r.status_code == 404
    assert bartek.get(f"/habits/{hid}").status_code == 404


def test_csrf_and_origin_are_enforced(app, ala):
    make_habit(ala)
    hid = habit_id(app)
    day = today_local(app).isoformat()
    bad = ala.c.post(
        f"/entries/{hid}",
        data={"date": day, "state": "full"},
        headers={"Origin": "http://testserver", "X-CSRF-Token": "nope"},
    )
    assert bad.status_code == 403
    cross = ala.c.post(
        f"/entries/{hid}",
        data={"date": day, "state": "full"},
        headers={"Origin": "https://evil.example", "X-CSRF-Token": ala.csrf},
    )
    assert cross.status_code == 403
    missing = ala.c.post(
        f"/entries/{hid}",
        data={"date": day, "state": "full"},
        headers={"Origin": "http://testserver"},
    )
    assert missing.status_code == 403
    with app.state.db.read() as s:
        assert s.scalars(select(m.Entry)).all() == []


def test_html_escaping_of_user_text(app, ala):
    make_habit(ala, name="<script>alert(1)</script>")
    page = ala.get("/").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert re.search(r"Content-Security-Policy", str(ala.get("/").headers), re.I)
