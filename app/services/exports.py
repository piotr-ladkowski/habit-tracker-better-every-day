"""Personal exports, scoped to the requesting owner. Never includes the other person's data."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m


def _iso(v):
    return v.isoformat() if v is not None else None


def habits_csv(s: Session, user_id: int) -> str:
    """One row per recorded entry, with the habit rules that applied on that day."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(
        [
            "habit_id",
            "habit_name",
            "local_date",
            "state",
            "value",
            "note",
            "rule_version_id",
            "schedule",
            "weight",
            "min_credit",
            "revision",
            "created_at_utc",
            "updated_at_utc",
        ]
    )
    rows = s.execute(
        select(m.Entry, m.HabitVersion)
        .join(m.HabitVersion, m.HabitVersion.id == m.Entry.version_id)
        .where(m.Entry.user_id == user_id)
        .order_by(m.Entry.local_date, m.Entry.habit_id)
    )
    for e, v in rows:
        w.writerow(
            [
                e.habit_id,
                _csv_safe(v.name),
                e.local_date.isoformat(),
                e.state,
                e.value,
                _csv_safe(e.note or ""),
                v.id,
                v.schedule,
                v.weight,
                v.min_credit,
                e.revision,
                _iso(e.created_at),
                _iso(e.updated_at),
            ]
        )
    return out.getvalue()


def _csv_safe(text: str) -> str:
    """Neutralise spreadsheet formula injection in exported text."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def personal_json(s: Session, user_id: int) -> dict:
    u = s.get(m.User, user_id)
    assert u is not None
    habits = s.scalars(select(m.Habit).where(m.Habit.user_id == user_id)).all()
    hid = [h.id for h in habits]
    versions = s.scalars(
        select(m.HabitVersion)
        .where(m.HabitVersion.habit_id.in_(hid or [-1]))
        .order_by(m.HabitVersion.habit_id, m.HabitVersion.effective_from, m.HabitVersion.id)
    ).all()
    cols = lambda row: {c.name: _jsonable(getattr(row, c.name)) for c in row.__table__.columns}  # noqa: E731
    goals = s.scalars(select(m.Goal).where(m.Goal.user_id == user_id)).all()
    return {
        "exported_at": datetime.now(UTC).isoformat(),
        "profile": {
            "display_name": u.display_name,
            "timezone": u.timezone,
            "theme": u.theme,
            "accent": u.accent,
            "week_start": u.week_start,
        },
        "habits": [cols(h) for h in habits],
        "habit_versions": [cols(v) for v in versions],
        "entries": [
            cols(e)
            for e in s.scalars(
                select(m.Entry).where(m.Entry.user_id == user_id).order_by(m.Entry.local_date)
            )
        ],
        "entry_events": [
            cols(e)
            for e in s.scalars(
                select(m.EntryEvent)
                .where(m.EntryEvent.user_id == user_id)
                .order_by(m.EntryEvent.id)
            )
        ],
        "pauses": [cols(p) for p in s.scalars(select(m.Pause).where(m.Pause.user_id == user_id))],
        "confirmations": [
            cols(c)
            for c in s.scalars(select(m.Confirmation).where(m.Confirmation.user_id == user_id))
        ],
        "goals": [
            {
                **cols(g),
                "milestones": [cols(x) for x in g.milestones],
                "updates": [cols(x) for x in g.updates],
            }
            for g in goals
        ],
        "reviews": [
            cols(r) for r in s.scalars(select(m.Review).where(m.Review.user_id == user_id))
        ],
        "checkins": [
            cols(c) for c in s.scalars(select(m.CheckIn).where(m.CheckIn.user_id == user_id))
        ],
        "assessments": [
            cols(a) for a in s.scalars(select(m.Assessment).where(m.Assessment.user_id == user_id))
        ],
        "achievements": [
            cols(a)
            for a in s.scalars(
                select(m.AchievementAward).where(m.AchievementAward.user_id == user_id)
            )
        ],
        "audit_log": [
            cols(a) for a in s.scalars(select(m.AuditLog).where(m.AuditLog.user_id == user_id))
        ],
    }


def _jsonable(v):
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v
