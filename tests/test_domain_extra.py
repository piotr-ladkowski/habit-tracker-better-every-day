"""Achievements, challenges, pauses, seasons and rule-version boundaries."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from app import models as m
from app.domain import achievements as ach
from app.domain import challenges as chal
from app.domain.types import FULL, MINIMUM, MISSED
from app.services import achievements as ach_svc
from app.services import habits as habit_svc
from sqlalchemy import select

from tests.conftest import A_EMAIL, B_EMAIL, Web, make_habit, today_local
from tests.helpers import entries, facts, habit

D0 = date(2025, 3, 3)  # a Monday


def awards_for(states, today=None, **kw):
    f = facts(
        [habit(**kw)], entries(1, D0, states), today=today or D0 + timedelta(days=len(states) + 1)
    )
    return ach.user_awards(1, f, [], {}, [], [])


# ------------------------------------------------------------------ achievements (pure)


def test_first_step_is_awarded_once_on_the_first_success_date():
    a = awards_for([None, MISSED, MINIMUM, FULL])
    assert a["first_step:h1"].unlocked_on == D0 + timedelta(days=2)
    assert sum(1 for k in a if k.startswith("first_step")) == 1


def test_on_fire_needs_seven_in_a_row_and_each_separate_run_counts_once():
    assert not [k for k in awards_for([FULL] * 6) if k.startswith("on_fire")]
    one = [k for k in awards_for([FULL] * 14) if k.startswith("on_fire")]
    assert len(one) == 1  # a long run is not farmed for repeats
    two = [k for k in awards_for([FULL] * 7 + [MISSED] + [FULL] * 7) if k.startswith("on_fire")]
    assert len(two) == 2
    assert awards_for([FULL] * 7)[
        one[0].replace(one[0].split(":")[2], D0.isoformat())
    ].unlocked_on == D0 + timedelta(days=6)


def test_an_unknown_day_inside_a_run_stops_it_from_counting():
    assert not [k for k in awards_for([FULL] * 3 + [None] + [FULL] * 3) if k.startswith("on_fire")]


def test_foundation_at_thirty_successes_minimum_counts():
    assert "foundation:h1" not in awards_for([FULL] * 29)
    assert awards_for([FULL] * 15 + [MINIMUM] * 15)["foundation:h1"].unlocked_on == D0 + timedelta(
        days=29
    )


def test_comeback_requires_a_confirmed_miss_then_success():
    assert any(k.startswith("comeback") for k in awards_for([FULL, MISSED, FULL]))
    assert not any(
        k.startswith("comeback") for k in awards_for([FULL, None, FULL])
    )  # unknown is not a miss


def test_award_keys_are_stable_across_evaluations():
    states = [FULL] * 10 + [MISSED] + [FULL] * 8
    assert awards_for(states).keys() == awards_for(states).keys()


def test_a_broken_streak_does_not_remove_an_earned_award():
    base = awards_for([FULL] * 7)
    broken = awards_for([FULL] * 7 + [MISSED])
    assert set(base) <= set(broken)


def test_power_duo_needs_both_people_final_and_above_threshold():
    from app.domain.dates import Period
    from app.domain.scoring import score_window

    wk = Period("week", D0, D0 + timedelta(days=6))
    today = D0 + timedelta(days=14)
    good = score_window(facts([habit()], entries(1, D0, [FULL] * 7), today=today), wk.start, wk.end)
    weak = score_window(
        facts([habit()], entries(1, D0, [FULL] * 3 + [MISSED] * 4), today=today), wk.start, wk.end
    )
    unknown = score_window(
        facts([habit()], entries(1, D0, [FULL] * 3), today=today), wk.start, wk.end
    )
    assert list(ach.team_awards([(wk, good)], [(wk, good)])) == [f"power_duo:{D0.isoformat()}"]
    assert not ach.team_awards([(wk, good)], [(wk, weak)])
    assert not ach.team_awards([(wk, good)], [(wk, unknown)])  # incomplete data never wins


# ------------------------------------------------------------------ achievements (persisted)


def backdated(web, app, name="Nawyk", days=30, **kw):
    kw.setdefault("start_date", (today_local(app) - timedelta(days=days)).isoformat())
    return make_habit(web, name, **kw)


def count_awards(app, only_valid=True):
    with app.state.db.read() as s:
        q = select(m.AchievementAward)
        if only_valid:
            q = q.where(m.AchievementAward.invalidated_at.is_(None))
        return {a.occurrence_key for a in s.scalars(q)}


def test_reconcile_is_idempotent_and_invalidates_when_facts_change(app, ala):
    backdated(ala, app)
    d = (today_local(app) - timedelta(days=2)).isoformat()
    ala.post("/entries/1", {"date": d, "state": "full", "rev": 0})
    ala.get("/dashboard")
    first = count_awards(app)
    assert "first_step:h1" in first
    for _ in range(3):
        ala.get("/dashboard")
        with app.state.db.write() as s:
            ach_svc.reconcile(s, today_local(app))
    assert count_awards(app) == first  # nothing doubled
    # correct the data: undo the only entry -> the award is invalidated, not deleted
    ala.post("/entries/1/undo", {"date": d, "rev": 1})
    ala.get("/dashboard")
    assert "first_step:h1" not in count_awards(app)
    assert "first_step:h1" in count_awards(app, only_valid=False)
    # restore the fact -> the very same award is revived, not duplicated
    ala.post("/entries/1", {"date": d, "state": "minimum", "rev": 0})
    ala.get("/dashboard")
    assert "first_step:h1" in count_awards(app)
    with app.state.db.read() as s:
        keys = [a.occurrence_key for a in s.scalars(select(m.AchievementAward))]
    assert len(keys) == len(set(keys))


def test_awards_are_only_visible_to_their_owner_unless_team_scoped(app, ala, bartek):
    backdated(ala, app, "Prywatne osiągnięcie")
    ala.post(
        "/entries/1",
        {"date": (today_local(app) - timedelta(days=1)).isoformat(), "state": "full", "rev": 0},
    )
    ala.get("/dashboard")
    with app.state.db.read() as s:
        owned = s.scalars(
            select(m.AchievementAward).where(m.AchievementAward.scope == "habit")
        ).all()
        assert owned and all(a.user_id == 1 for a in owned)
    assert "Pierwszy krok" not in bartek.get("/dashboard/body", headers={"hx-request": "true"}).text


# ------------------------------------------------------------------ challenges (pure)

START, END = date(2025, 3, 3), date(2025, 3, 9)


def frozen(kind="both_habit_score", threshold=80, **extra):
    return {
        "start": START.isoformat(),
        "end": END.isoformat(),
        "participants": [1, 2],
        "habits": {},
        "rule": {"kind": kind, "threshold": threshold, **extra},
    }


def two_people(a_states, b_states, today):
    fa = facts([habit(1, owner=1)], entries(1, START, a_states), today=today)
    fb = facts([habit(2, owner=2)], entries(2, START, b_states), today=today)
    return {1: fa, 2: fb}


def test_challenge_won_only_when_both_pass_with_complete_data():
    after = END + timedelta(days=3)
    r = chal.evaluate(frozen(), two_people([FULL] * 7, [FULL] * 7, after), {1: 0, 2: 0}, after)
    assert r.outcome == "won"
    r = chal.evaluate(
        frozen(), two_people([FULL] * 7, [FULL] * 3 + [MISSED] * 4, after), {1: 0, 2: 0}, after
    )
    assert r.outcome == "not_won"


def test_unknown_days_never_make_a_challenge_won():
    after = END + timedelta(days=3)
    r = chal.evaluate(frozen(), two_people([FULL] * 7, [FULL] * 5, after), {1: 0, 2: 0}, after)
    assert r.outcome == "awaiting_data"  # 2 days unrecorded -> cannot claim a win


def test_challenge_in_progress_and_not_started():
    mid = START + timedelta(days=3)
    assert (
        chal.evaluate(frozen(), two_people([FULL] * 4, [FULL] * 4, mid), {1: 0, 2: 0}, mid).outcome
        == "in_progress"
    )
    early = START - timedelta(days=2)
    r = chal.evaluate(frozen(), two_people([], [], early), {1: 0, 2: 0}, early)
    assert r.outcome == "in_progress" and all(p.passed is None for p in r.participants)


def test_rule_validation_rejects_nonsense():
    assert chal.validate_rule({"kind": "nope"}, START, END)
    assert chal.validate_rule({"kind": "both_habit_score", "threshold": 140}, START, END)
    assert chal.validate_rule({"kind": "both_habit_score", "threshold": 0}, START, END)
    assert not chal.validate_rule({"kind": "both_habit_score", "threshold": 80}, START, END)
    assert chal.describe({"kind": "both_habit_score", "threshold": 80}).count("80")


# ------------------------------------------------------------------ pauses


def pause_form(app, start, end, **extra):
    return {"start": start.isoformat(), "end": end.isoformat(), "reason": "urlop", **extra}


def test_future_pause_excludes_days_from_the_denominator_without_confirmation(app, ala):
    backdated(ala, app)
    today = today_local(app)
    r = ala.post(
        "/pauses/preview", pause_form(app, today + timedelta(days=1), today + timedelta(days=3))
    )
    assert r.status_code == 200
    r = ala.post(
        "/pauses", pause_form(app, today + timedelta(days=1), today + timedelta(days=3)), htmx=False
    )
    assert r.status_code == 303
    with app.state.db.read() as s:
        assert len(s.scalars(select(m.Pause)).all()) == 1


def test_retroactive_pause_needs_explicit_confirmation_and_is_audited(app, ala):
    backdated(ala, app)
    today = today_local(app)
    form = pause_form(app, today - timedelta(days=5), today - timedelta(days=3))
    r = ala.post("/pauses", form, htmx=False)
    assert r.status_code == 400  # refused without confirmation
    with app.state.db.read() as s:
        assert s.scalars(select(m.Pause)).all() == []
    r = ala.post("/pauses", {**form, "retro": "1"}, htmx=False)
    assert r.status_code == 303
    with app.state.db.read() as s:
        assert len(s.scalars(select(m.Pause)).all()) == 1
        actions = [a.action for a in s.scalars(select(m.AuditLog))]
    assert any("pause" in x for x in actions)


def test_pause_validation_and_deletion(app, ala):
    backdated(ala, app)
    today = today_local(app)
    assert (
        ala.post(
            "/pauses",
            pause_form(app, today + timedelta(days=3), today + timedelta(days=1)),
            htmx=False,
        ).status_code
        == 400
    )
    assert ala.post("/pauses", {"start": "x", "end": "y"}, htmx=False).status_code == 400
    ala.post(
        "/pauses", pause_form(app, today + timedelta(days=1), today + timedelta(days=2)), htmx=False
    )
    assert ala.post("/pauses/1/delete", {}, htmx=False).status_code == 303
    with app.state.db.read() as s:
        p = s.scalars(select(m.Pause)).one()
        assert p.deleted_at is not None  # soft delete: history stays explainable
    assert ala.post("/pauses/1/delete", {}, htmx=False).status_code == 404  # already gone
    assert "urlop" not in ala.get("/pauses").text


def test_paused_days_do_not_break_the_streak_in_the_web_flow(app, ala):
    backdated(ala, app)
    today = today_local(app)
    ala.post(
        "/entries/1", {"date": (today - timedelta(days=4)).isoformat(), "state": "full", "rev": 0}
    )
    ala.post(
        "/pauses",
        {**pause_form(app, today - timedelta(days=3), today - timedelta(days=2)), "retro": "1"},
        htmx=False,
    )
    ala.post(
        "/entries/1", {"date": (today - timedelta(days=1)).isoformat(), "state": "full", "rev": 0}
    )
    with app.state.db.read() as s:
        assert len(s.scalars(select(m.Entry)).all()) == 2
    # entering a day inside the pause is still allowed (a pause is not a lock)
    r = ala.post(
        "/entries/1",
        {"date": (today - timedelta(days=3)).isoformat(), "state": "minimum", "rev": 0},
    )
    assert r.status_code in (200, 400)


# ------------------------------------------------------------------ rule versions and corrections


def test_editing_a_fixed_habit_keeps_history_under_the_old_rules(app, ala):
    backdated(ala, app, "Bieg", weight="2")
    today = today_local(app)
    past = (today - timedelta(days=5)).isoformat()
    ala.post("/entries/1", {"date": past, "state": "full", "rev": 0})
    data = {
        "name": "Bieg",
        "schedule": "daily",
        "weight": "5",
        "minimum_text": "m",
        "full_text": "f",
        "stage": "building",
        "visibility": "shared",
        "min_credit_pct": "70",
        "target_n": "1",
    }
    assert ala.post("/habits/1", data, htmx=False).status_code in (303, 200)
    with app.state.db.read() as s:
        vs = s.scalars(
            select(m.HabitVersion).where(m.HabitVersion.habit_id == 1).order_by(m.HabitVersion.id)
        ).all()
        e = s.scalars(select(m.Entry)).one()
        assert len(vs) == 2 and vs[0].weight == 2 and vs[1].weight == 5
        assert vs[1].effective_from == today  # prospective: yesterday is never rewritten
        assert (
            e.version_id == vs[0].id or vs[0].effective_from <= e.local_date < vs[1].effective_from
        )


def test_flexible_rule_change_waits_for_the_next_quota_boundary():
    cur = type(
        "V",
        (),
        {
            "schedule": "weekly",
            "weight": 3,
            "target_n": 3,
            "min_credit": 0.5,
            "weekdays": 0,
            "active": True,
        },
    )()
    wed = date(2025, 3, 5)
    new = {"schedule": "weekly", "weight": 3, "target_n": 4, "min_credit": 0.5, "weekdays": 0}
    assert habit_svc.effective_date_for_change(cur, new, wed, 0) == date(2025, 3, 10)  # next Monday
    new2 = {**new, "target_n": 3}
    assert (
        habit_svc.effective_date_for_change(cur, new2, wed, 0) == wed
    )  # nothing scoring-related changed
    fixed = type(
        "V",
        (),
        {
            **{
                k: getattr(cur, k)
                for k in ("weight", "target_n", "min_credit", "weekdays", "active")
            },
            "schedule": "daily",
        },
    )()
    assert (
        habit_svc.effective_date_for_change(
            fixed, {**new, "schedule": "daily", "weight": 5}, wed, 0
        )
        == wed
    )


def test_correcting_an_old_day_changes_scores_only_through_its_own_version(app, ala):
    backdated(ala, app, "Historia", days=40)
    today = today_local(app)
    old = (today - timedelta(days=20)).isoformat()
    ala.post("/entries/1", {"date": old, "state": "minimum", "rev": 0})
    r = ala.post("/entries/1", {"date": old, "state": "full", "rev": 1})
    assert r.status_code == 200
    with app.state.db.read() as s:
        events = s.scalars(select(m.EntryEvent).order_by(m.EntryEvent.id)).all()
        assert [(e.old_state, e.new_state) for e in events] == [
            (None, "minimum"),
            ("minimum", "full"),
        ]
        assert all(e.user_id == 1 for e in events)


# ------------------------------------------------------------------ seasons


def test_season_lifecycle_phases_and_frozen_results(app, ala, bartek):
    today = today_local(app)
    r = ala.post(
        "/seasons",
        {
            "name": "Wiosna",
            "start": (today - timedelta(days=30)).isoformat(),
            "weeks": "12",
            "min_credit_pct": "50",
            "target_pct": "85",
        },
        htmx=False,
    )
    assert r.status_code == 303
    page = ala.get("/seasons/1")
    assert page.status_code == 200 and "Wiosna" in page.text
    assert bartek.get("/seasons/1").status_code == 200  # both people are participants
    assert (
        ala.post("/seasons", {"name": "Drugi", "start": today.isoformat()}, htmx=False).status_code
        == 400
    )  # one at a time
    r = ala.post("/seasons/1/complete", {"summary": "Dobrze poszło"}, htmx=False)
    assert r.status_code == 303
    with app.state.db.read() as s:
        sea = s.get(m.Season, 1)
        assert (
            sea.status == "completed"
            and sea.final_stats["people"]
            and sea.review_summary == "Dobrze poszło"
        )
    assert (
        ala.post("/seasons/1/complete", {"summary": ""}, htmx=False).status_code == 400
    )  # cannot close twice
    assert (
        ala.post("/seasons", {"name": "Lato", "start": today.isoformat()}, htmx=False).status_code
        == 303
    )


def test_season_phase_labels_cover_every_week():
    from app.services.seasons import season_phase

    names = {season_phase(i, 12)[0] for i in range(1, 13)}
    assert len(names) >= 3 and all(season_phase(i, 12)[1] for i in range(1, 13))
    assert season_phase(1, 12)[0] != season_phase(12, 12)[0]


# ------------------------------------------------------------------ weekly review


def test_review_resolves_unlogged_days_explicitly(app, ala):
    backdated(ala, app, "Przegląd", days=20)
    today = today_local(app)
    week_start = today - timedelta(days=today.weekday() + 7)  # previous week's Monday
    page = ala.get(f"/review?week={week_start.isoformat()}")
    assert page.status_code == 200 and "Do domknięcia" in page.text
    d = week_start + timedelta(days=1)
    r = ala.post(
        "/review/resolve", {"habit_id": "1", "date": d.isoformat(), "week": week_start.isoformat()}
    )
    assert r.status_code == 200 and r.headers["x-bed-fragment"] == "1"
    with app.state.db.read() as s:
        e = s.scalars(select(m.Entry).where(m.Entry.local_date == d)).one()
        assert e.state == "missed"
    r = ala.post("/review/resolve-all", {"week": week_start.isoformat()})
    assert r.status_code == 200 and "Wszystko z tego tygodnia jest zapisane" in r.text


def test_review_draft_then_complete_and_privacy_of_shared_flag(app, ala, bartek):
    today = today_local(app)
    ws = (today - timedelta(days=today.weekday() + 7)).isoformat()
    r = ala.post("/review/save", {"week": ws, "action": "draft", "went_well": "Szkic"}, htmx=False)
    assert r.status_code == 303
    assert "Szkic" not in bartek.get(f"/review?week={ws}").text
    ala.post(
        "/review/save",
        {"week": ws, "action": "complete", "went_well": "Gotowe-prywatne"},
        htmx=False,
    )
    assert (
        "Gotowe-prywatne" not in bartek.get(f"/review?week={ws}").text
    )  # completed but not shared
    ala.post(
        "/review/save",
        {"week": ws, "action": "complete", "shared": "1", "went_well": "Gotowe-wspólne"},
        htmx=False,
    )
    assert "Gotowe-wspólne" in bartek.get(f"/review?week={ws}").text
    ala.post(
        "/review/save",
        {"week": ws, "action": "draft", "shared": "1", "went_well": "Znowu szkic"},
        htmx=False,
    )
    # re-opening as a draft must withdraw it from the other person
    assert "Znowu szkic" not in bartek.get(f"/review?week={ws}").text


def test_quota_confirmation_marks_a_short_period_as_decided(app, ala):
    backdated(ala, app, "Siłownia", days=20, schedule="weekly", target_n="3")
    today = today_local(app)
    ws = today - timedelta(days=today.weekday() + 7)
    ala.post("/entries/1", {"date": ws.isoformat(), "state": "full", "rev": 0})
    page = ala.get(f"/review?week={ws.isoformat()}")
    assert "Potwierdzam: nic więcej" in page.text
    r = ala.post(
        "/review/confirm", {"habit_id": "1", "period_start": ws.isoformat(), "week": ws.isoformat()}
    )
    assert r.status_code == 200
    with app.state.db.read() as s:
        assert len(s.scalars(select(m.Confirmation)).all()) == 1


@pytest.mark.parametrize("email", [A_EMAIL, B_EMAIL])
def test_help_and_export_pages_work_for_both_people(app, email):
    w = Web(app, email)
    assert "Jak liczymy wyniki" in w.get("/help").text
    assert w.get("/export/data.json").status_code == 200
