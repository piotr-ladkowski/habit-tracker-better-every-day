"""Cross-user isolation, injection, request hardening and privacy of shared views."""

from __future__ import annotations

from datetime import timedelta

import pytest
from app import models as m
from sqlalchemy import select

from tests.conftest import Web, make_habit, today_local

XSS = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'


def yesterday(app):
    return (today_local(app) - timedelta(days=1)).isoformat()


def mk(web, app, name="Nawyk", **kw):
    kw.setdefault("start_date", (today_local(app) - timedelta(days=60)).isoformat())
    return make_habit(web, name, **kw)


def test_malformed_input_gets_a_polish_400_and_never_echoes_values(app, ala):
    secret = "PRIVATE-NOTE-123"
    r = ala.post("/entries/1", {"date": secret, "state": "full", "rev": 0})
    assert r.status_code == 400 and secret not in r.text
    assert r.headers["content-type"].startswith("text/plain") and "x-bed-message" in r.headers
    r = ala.post("/entries/abc", {"date": "2025-01-01", "state": "full", "rev": 0})
    assert r.status_code == 400
    r = ala.post("/entries/1", {}, htmx=False)  # non-HTMX gets an HTML error page
    assert r.status_code == 400 and "text/html" in r.headers["content-type"]
    assert '"detail"' not in r.text


def test_other_users_habits_are_invisible_for_every_mutation(app, ala, bartek):
    mk(bartek, app, "Cudzy")
    d = yesterday(app)
    for path, data in [
        ("/entries/1", {"date": d, "state": "full", "rev": 0}),
        ("/entries/1/undo", {"date": d, "rev": 0}),
        ("/habits/1/archive", {}),
        ("/habits/1/restore", {}),
        (
            "/habits/1",
            {
                "name": "Przejęty",
                "schedule": "daily",
                "weight": "3",
                "minimum_text": "m",
                "full_text": "f",
                "stage": "building",
                "visibility": "shared",
                "min_credit_pct": "50",
                "target_n": "1",
            },
        ),
    ]:
        r = ala.post(path, data, htmx=False)
        assert r.status_code == 404, (path, r.status_code)
    assert ala.get("/habits/1").status_code == 404
    with app.state.db.read() as s:
        assert s.scalar(select(m.Entry.id)) is None
        assert s.scalar(select(m.Habit.archived_at).where(m.Habit.id == 1)) is None
        assert s.scalar(select(m.HabitVersion.name)) == "Cudzy"


def test_other_users_goals_and_pauses_are_invisible(app, ala, bartek):
    r = bartek.post(
        "/goals",
        {"title": "Tajny cel", "kind": "binary", "visibility": "private", "priority": "3"},
        htmx=False,
    )
    assert r.status_code in (303, 200), r.text[:200]
    assert ala.get("/goals/1").status_code == 404
    assert "Tajny cel" not in ala.get("/goals").text
    assert ala.post("/goals/1/progress", {"value": "1"}).status_code == 404
    r = bartek.post(
        "/pauses",
        {
            "start": today_local(app).isoformat(),
            "end": (today_local(app) + timedelta(days=2)).isoformat(),
            "reason": "urlop",
        },
        htmx=False,
    )
    assert r.status_code == 303
    with app.state.db.read() as s:
        assert s.scalar(select(m.Pause.user_id)) == 2  # the pause really exists and is Bartek's
    assert ala.post("/pauses/1/delete", {}, htmx=False).status_code == 404
    with app.state.db.read() as s:
        assert s.scalar(select(m.Pause.id)) is not None


def test_private_habits_never_appear_to_the_other_person_but_count_in_aggregates(app, ala, bartek):
    mk(ala, app, "PRYWATNY-NAWYK-ALI", visibility="private")
    ala.post("/entries/1", {"date": yesterday(app), "state": "full", "rev": 0})
    for path in (
        "/",
        "/dashboard",
        "/dashboard/body",
        "/calendar?common=1",
        "/analytics",
        "/habits",
        "/challenges",
        "/goals",
        "/review",
        "/seasons",
        "/export/data.json",
        "/export/habits.csv",
    ):
        text = bartek.get(path, headers={"hx-request": "true"} if "body" in path else {}).text
        assert "PRYWATNY-NAWYK-ALI" not in text, path
    # ...yet the private habit still counts toward the owner's own aggregate score
    assert "100" in ala.get("/dashboard/body", headers={"hx-request": "true"}).text


def test_common_habit_comparison_shows_shared_but_not_private_counterparts(app, ala, bartek):
    mk(ala, app, "Ruch Ali", common_name="Ruch dzienny", visibility="shared")
    mk(bartek, app, "Ruch Bartka SEKRET", common_name="Ruch dzienny", visibility="private")
    d = yesterday(app)
    ala.post("/entries/1", {"date": d, "state": "full", "rev": 0})
    bartek.post("/entries/2", {"date": d, "state": "full", "rev": 0})
    a_view = ala.get("/dashboard/body", headers={"hx-request": "true"}).text
    assert (
        "Ruch dzienny" not in a_view
    )  # Bartek's private habit is never published through the template
    assert "Ruch Bartka SEKRET" not in a_view
    with app.state.db.write() as s:  # Bartek now shares it
        v = s.scalars(select(m.HabitVersion).where(m.HabitVersion.habit_id == 2)).one()
        v.visibility = "shared"
    a_view = ala.get("/dashboard/body", headers={"hx-request": "true"}).text
    assert "Ruch dzienny" in a_view
    assert "Ruch Bartka SEKRET" not in a_view  # only the common name, never the personal habit name


def test_checkins_and_review_text_are_private_even_when_scores_are_shared(app, ala, bartek):
    note = "NOTATKA-CHECKIN-TAJNA"
    ala.post(
        "/checkin", {"date": today_local(app).isoformat(), "mood": "2", "energy": "2", "note": note}
    )
    ala.post(
        "/review/save",
        {
            "week": today_local(app).isoformat(),
            "action": "complete",
            "shared": "",
            "went_well": "REFLEKSJA-TAJNA",
        },
        htmx=False,
    )
    for path in (
        "/",
        "/dashboard",
        "/review",
        "/analytics",
        "/analytics/section/checkins",
        "/calendar",
    ):
        t = bartek.get(path).text
        assert note not in t and "REFLEKSJA-TAJNA" not in t, path


def test_user_text_is_escaped_everywhere_it_is_rendered(app, ala, bartek):
    mk(ala, app, XSS, full_text=XSS, minimum_text=XSS)
    ala.post("/entries/1", {"date": yesterday(app), "state": "full", "rev": 0, "note": XSS})
    ala.post(
        "/goals",
        {"title": XSS, "kind": "binary", "visibility": "shared", "priority": "3"},
        htmx=False,
    )
    ala.post(
        "/checkin", {"date": today_local(app).isoformat(), "mood": "3", "energy": "3", "note": XSS}
    )
    pages = [
        "/",
        "/habits",
        "/habits/1",
        "/goals",
        "/goals/1",
        "/dashboard",
        "/calendar",
        "/calendar?habit=1",
        "/analytics",
        "/analytics/section/habits",
        "/review",
        "/challenges",
        "/export/habits.csv",
    ]
    for web in (ala, bartek):
        for path in pages:
            r = web.get(path)
            if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
                continue
            assert "<script>alert" not in r.text and "<img src=x" not in r.text, (
                path,
                web.base_url,
            )
            assert "onerror=alert" not in r.text.replace("&#34;", '"').replace(
                "onerror=alert(2)&gt;", ""
            )


@pytest.mark.parametrize(
    ("path", "ctype"), [("/", "text/html"), ("/export/data.json", "application/json")]
)
def test_responses_are_private_no_store_with_hardened_headers(app, ala, path, ctype):
    r = ala.get(path)
    h = r.headers
    assert "no-store" in h["cache-control"] and "private" in h["cache-control"]
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] in ("no-referrer", "same-origin")
    assert (
        h["x-frame-options"] == "DENY" or "frame-ancestors 'none'" in h["content-security-policy"]
    )
    csp = h["content-security-policy"]
    assert (
        "default-src 'none'" in csp and "'unsafe-inline'" not in csp and "'unsafe-eval'" not in csp
    )
    assert (
        "script-src 'self'" in csp
        and "frame-ancestors 'none'" in csp
        and "form-action 'self'" in csp
    )
    assert "permissions-policy" in h
    assert "server" not in h or h["server"] not in ("uvicorn",)


def test_pages_use_no_inline_scripts_styles_or_external_origins(app, ala):
    import re

    mk(ala, app)
    ala.post("/entries/1", {"date": yesterday(app), "state": "full", "rev": 0})
    for path in (
        "/",
        "/dashboard",
        "/analytics",
        "/calendar",
        "/habits",
        "/goals",
        "/settings",
        "/review",
        "/help",
    ):
        t = ala.get(path).text
        assert not re.search(
            r"<script(?![^>]*\bsrc=)(?![^>]*type=\"application/json\")[^>]*>", t
        ), path
        assert not re.search(
            r"\sstyle=",
            t,
        ), path
        assert not re.search(r"\son(click|change|submit|load|error)=", t), path
        assert not re.search(r"""(?:src|href)=["']https?://""", t), path
        assert "cdn." not in t and "googleapis" not in t


def test_openapi_and_docs_are_disabled(app, ala):
    for p in ("/openapi.json", "/docs", "/redoc"):
        assert ala.get(p).status_code == 404


def test_oversized_bodies_are_rejected_before_parsing(app, ala):
    r = ala.post(
        "/entries/1", {"date": "2025-01-01", "state": "full", "rev": 0, "note": "x" * 300_000}
    )
    assert r.status_code == 413


def test_static_assets_are_public_but_not_listing_or_traversal(app):
    from fastapi.testclient import TestClient

    c = TestClient(app, base_url="http://testserver")
    assert c.get("/static/app.css").status_code in (200, 401)
    for p in ("/static/../config.py", "/static/%2e%2e/config.py", "/static/", "/static/vendor/"):
        assert c.get(p).status_code in (400, 401, 404), p


def test_session_cookie_flags(app, ala):
    r = ala.c.get("/more")
    cookies = r.headers.get_list("set-cookie") if hasattr(r.headers, "get_list") else []
    ala.c.cookies.clear()
    ala.c.cookies.set("bed_dev_email", "ala@test.local")
    r = ala.c.get("/more")
    sc = " ".join(r.headers.get_list("set-cookie"))
    assert (
        "bed_session=" in sc and "HttpOnly" in sc and "SameSite=Lax" in sc or "SameSite=lax" in sc
    )
    del cookies


def test_state_changing_requests_need_csrf_and_same_origin(app, ala):
    mk(ala, app)
    d = yesterday(app)
    data = {"date": d, "state": "full", "rev": 0}
    assert ala.c.post("/entries/1", data=data).status_code == 403  # no token
    assert (
        ala.c.post("/entries/1", data=data, headers={"X-CSRF-Token": "forged"}).status_code == 403
    )
    bad = {"X-CSRF-Token": ala.csrf, "Origin": "https://evil.example"}
    assert ala.c.post("/entries/1", data=data, headers=bad).status_code == 403
    assert (
        ala.c.post(
            "/entries/1", data=data, headers={"X-CSRF-Token": ala.csrf, "Origin": "null"}
        ).status_code
        == 403
    )
    cross = {"X-CSRF-Token": ala.csrf, "Origin": ala.base_url, "Sec-Fetch-Site": "cross-site"}
    assert ala.c.post("/entries/1", data=data, headers=cross).status_code == 403
    # a token from another session or user does not validate
    other = Web(app, "bartek@test.local")
    assert (
        ala.c.post(
            "/entries/1", data=data, headers={"X-CSRF-Token": other.csrf, "Origin": ala.base_url}
        ).status_code
        == 403
    )
    assert ala.post("/entries/1", data).status_code == 200
    # GET never changes state
    with app.state.db.read() as s:
        assert len(s.scalars(select(m.Entry)).all()) == 1
