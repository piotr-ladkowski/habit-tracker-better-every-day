"""Development-only sample data: two demo identities with plausible, deterministic history.

Never imported on a production path: ``seed-demo`` refuses ``APP_ENV=production``.
"""

from __future__ import annotations

import random
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.config import Settings
from app.db import Database
from app.domain.dates import daterange, local_today, period_containing
from app.domain.schedule import quota_for_period
from app.services import accounts
from app.services.habits import TEMPLATES
from app.services.loader import load_user, weekday_bits

DEMO_EMAILS = ["demo.one@local.test", "demo.two@local.test"]
DEMO_NAMES = ["Ala", "Bartek"]

PLANS = [
    [
        ("meditation", {}, "shared", True),
        ("journaling", {}, "shared", False),
        ("exercise", {}, "shared", False),
        ("reading", {"schedule": "weekdays", "weekdays": [0, 1, 2, 3, 4]}, "shared", False),
        ("sleep", {"name": "Rutyna wieczorna"}, "private", False),
    ],
    [
        ("meditation", {"weight": 5}, "shared", True),
        ("walking", {}, "shared", False),
        ("deep_work", {}, "shared", False),
        ("language", {}, "shared", False),
        ("exercise", {"name": "Siłownia"}, "shared", False),
        ("no_snus", {}, "shared", False),
    ],
]
DEMO_LINKS = {
    "meditation": (
        "https://www.youtube.com/results?search_query=medytacja+10+minut",
        "Medytacja 10 min",
    ),
}


def seed_demo(db: Database, settings: Settings, weeks: int = 26, years_of_data: float = 0.0) -> str:
    if years_of_data:
        weeks = int(years_of_data * 52)
    today = local_today(settings.app_timezone)
    start = today - timedelta(weeks=weeks)
    rng = random.Random(20260101)  # noqa: S311 - deterministic demo data, not security
    emails = settings.allowed_email_list[:2] or DEMO_EMAILS
    with db.write() as s:
        if s.scalar(select(m.Habit.id).limit(1)) is not None:
            return "database already contains habits; nothing seeded"
        palette = ["blue", "orange"]
        users: list[m.User] = []
        for i, email in enumerate(emails):
            u = s.scalar(select(m.User).where(m.User.email == email))
            if u is None:
                name = DEMO_NAMES[i] if i < len(DEMO_NAMES) else f"Demo {i + 1}"
                u = m.User(
                    email=email,
                    display_name=name,
                    initials=accounts.initials_of(name),
                    accent=palette[i % 2],
                    timezone=settings.app_timezone,
                )
                s.add(u)
            users.append(u)
        s.flush()
        common = m.CommonHabit(name="Medytacja", created_by=users[0].id)
        s.add(common)
        s.flush()
        n_entries = 0
        for ui, u in enumerate(users):
            for key, overrides, visibility, is_common in PLANS[ui % 2]:
                t = {**TEMPLATES[key], **overrides}
                link, label = DEMO_LINKS.get(key, ("", ""))
                habit = m.Habit(
                    user_id=u.id,
                    template_key=key,
                    common_habit_id=common.id if is_common else None,
                    kind=t.get("kind", "build"),
                    icon=t.get("icon", ""),
                    link_url=link,
                    link_label=label,
                )
                s.add(habit)
                s.flush()
                weekdays = t.get("weekdays", [])
                s.add(
                    m.HabitVersion(
                        habit_id=habit.id,
                        effective_from=start,
                        name=t["name"],
                        category=t.get("category", ""),
                        weight=t.get("weight", 3),
                        schedule=t.get("schedule", "daily"),
                        weekdays=weekday_bits(weekdays),
                        target_n=t.get("target_n", 1),
                        minimum_text=t.get("minimum_text", ""),
                        full_text=t.get("full_text", ""),
                        identity=t.get("identity", ""),
                        trigger=t.get("trigger", ""),
                        fallback=t.get("fallback", ""),
                        visibility=visibility,
                    )
                )
            s.flush()
            if ui == 1:  # a five-day planned pause, a few weeks ago
                p0 = today - timedelta(days=23)
                s.add(
                    m.Pause(
                        user_id=u.id,
                        start_date=p0,
                        end_date=p0 + timedelta(days=4),
                        reason="Wyjazd",
                    )
                )
        s.flush()
        for u in users:
            n_entries += _seed_entries(s, u, start, today, rng, settings)
        _seed_extras(s, users, today, rng)
    return f"seeded {len(users)} users and {n_entries} entries ({weeks} weeks) for: " + ", ".join(
        emails
    )


def _seed_entries(
    s: Session, u: m.User, start, today, rng: random.Random, settings: Settings
) -> int:
    loaded = load_user(s, u.id, today, u.week_start)
    skill = 0.62 + 0.1 * rng.random()
    n = 0
    for hid, info in loaded.habits.items():
        v = info.versions[0]
        for d in daterange(start, today - timedelta(days=1)):
            if loaded.facts.paused(hid, d):
                continue
            recent = (today - d).days <= 2
            drift = min(0.15, (d - start).days / 800)  # people slowly improve
            p = skill + drift
            if v.schedule in ("daily", "weekdays"):
                if v.schedule == "weekdays" and d.weekday() > 4:
                    continue
                r = rng.random()
                if recent and r < 0.25:
                    continue  # recent days are still unlogged
                if r < p * 0.75:
                    state = "full"
                elif r < p:
                    state = "minimum"
                elif r < p + (1 - p) * 0.7:
                    state = "missed"
                else:
                    if rng.random() < 0.85:
                        state = "missed"
                    else:
                        continue
            else:  # weekly quota: roughly 2-3 sessions a week
                if rng.random() > (v.target_n / 7) * (0.6 + p * 0.5):
                    continue
                state = "full" if rng.random() < 0.7 else "minimum"
            s.add(m.Entry(habit_id=hid, user_id=u.id, local_date=d, state=state, version_id=v.id))
            n += 1
        # close finished quota periods with a confirmation so history is complete
        if v.schedule == "weekly":
            for d in daterange(start, today - timedelta(days=7)):
                if d.weekday() != u.week_start:
                    continue
                q = quota_for_period(
                    loaded.facts, info.domain, period_containing("week", d, u.week_start), "weekly"
                )
                if q and q.status == "incomplete" and rng.random() < 0.9:
                    s.add(m.Confirmation(habit_id=hid, user_id=u.id, period_start=q.period.start))
    s.flush()
    for d in daterange(today - timedelta(days=30), today - timedelta(days=1)):
        if rng.random() < 0.6:
            s.add(
                m.CheckIn(
                    user_id=u.id, local_date=d, energy=rng.randint(2, 5), mood=rng.randint(2, 5)
                )
            )
    return n


def _seed_extras(s: Session, users: list[m.User], today, rng) -> None:
    a, b = users[0], users[1]
    season = m.Season(
        name="Sezon jesienny",
        start_date=today - timedelta(weeks=5),
        end_date=today - timedelta(weeks=5) + timedelta(weeks=12) - timedelta(days=1),
        status="active",
        settings={"weeks": 12, "target_pct": 85},
    )
    s.add(season)
    s.flush()
    s.add_all([m.SeasonParticipant(season_id=season.id, user_id=u.id) for u in users])
    g1 = m.Goal(
        user_id=a.id,
        season_id=season.id,
        title="Przeczytać 12 książek",
        kind="numeric",
        unit="książek",
        start_date=today - timedelta(days=120),
        initial_value=0,
        current_value=5,
        target_value=12,
        visibility="shared",
        weight=3,
        next_action="Wybrać kolejną książkę",
    )
    g2 = m.Goal(
        user_id=a.id,
        season_id=season.id,
        title="Ukończyć kurs",
        kind="project",
        start_date=today - timedelta(days=60),
        visibility="private",
        weight=4,
        next_action="Moduł 4",
    )
    g3 = m.Goal(
        user_id=b.id,
        season_id=season.id,
        title="Przebiec 10 km",
        kind="numeric",
        unit="km",
        start_date=today - timedelta(days=90),
        initial_value=3,
        current_value=6.5,
        target_value=10,
        visibility="shared",
        weight=4,
    )
    s.add_all([g1, g2, g3])
    s.flush()
    for i, (title, done) in enumerate(
        [("Moduł 1", True), ("Moduł 2", True), ("Moduł 3", False), ("Egzamin", False)]
    ):
        s.add(
            m.GoalMilestone(
                goal_id=g2.id,
                title=title,
                position=i,
                weight=1.0,
                done_on=today - timedelta(days=30 - 10 * i) if done else None,
            )
        )
    for g, v in ((g1, 5), (g3, 6.5)):
        s.add(
            m.GoalUpdate(
                goal_id=g.id, local_date=today - timedelta(days=3), value=v, event="progress"
            )
        )
    s.add(
        m.Challenge(
            proposer_id=a.id,
            season_id=season.id,
            title="Obie osoby: 85% Habit Score przez 4 tygodnie",
            start_date=today - timedelta(weeks=3),
            end_date=today + timedelta(weeks=1) - timedelta(days=1),
            rule={"kind": "both_habit_score", "threshold": 85},
            reward="Wspólna kolacja",
            status="proposed",
        )
    )
