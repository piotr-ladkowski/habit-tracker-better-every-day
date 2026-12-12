"""Load a person's facts from SQLite into the pure domain structures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.domain import types as t
from app.domain.schedule import Facts

WEEKDAY_NAMES_SHORT = ["pon", "wt", "śr", "czw", "pt", "sob", "niedz"]


def weekday_set(bits: int) -> frozenset[int]:
    return frozenset(i for i in range(7) if bits >> i & 1)


def weekday_bits(days) -> int:
    out = 0
    for d in days:
        out |= 1 << int(d)
    return out


def to_domain_version(v: m.HabitVersion) -> t.HabitVersion:
    return t.HabitVersion(
        id=v.id,
        habit_id=v.habit_id,
        effective_from=v.effective_from,
        weight=v.weight,
        schedule=v.schedule,
        weekdays=weekday_set(v.weekdays),
        target_n=v.target_n,
        min_credit=v.min_credit,
        active=v.active,
    )


@dataclass
class HabitInfo:
    """A habit with its ORM versions, for display (names, texts) alongside the domain object."""

    row: m.Habit
    domain: t.Habit
    versions: list[m.HabitVersion]

    @property
    def id(self) -> int:
        return self.row.id

    def at(self, d: date) -> m.HabitVersion | None:
        dv = self.domain.version_at(d)
        if dv is None:
            return None
        return next((v for v in self.versions if v.id == dv.id), None)

    def latest(self) -> m.HabitVersion:
        return self.versions[-1]

    def current(self, today: date) -> m.HabitVersion:
        return self.at(today) or self.versions[0]


@dataclass
class Loaded:
    facts: Facts
    habits: dict[int, HabitInfo]

    def visible_ids(self, *, owner: bool) -> set[int]:
        """Habits whose names and per-habit detail may be shown to this viewer."""
        if owner:
            return set(self.habits)
        return {hid for hid, h in self.habits.items() if h.latest().visibility == "shared"}


def load_user(
    s: Session, user_id: int, today: date, week_start: int = 0, since: date | None = None
) -> Loaded:
    """Load one person's facts. ``since`` limits entries/confirmations for cheap, recent views;
    full-history views (scores over long windows, streaks) pass ``None``."""
    habit_rows = s.scalars(select(m.Habit).where(m.Habit.user_id == user_id)).all()
    ids = [h.id for h in habit_rows]
    versions: dict[int, list[m.HabitVersion]] = {i: [] for i in ids}
    if ids:
        for v in s.scalars(
            select(m.HabitVersion)
            .where(m.HabitVersion.habit_id.in_(ids))
            .order_by(m.HabitVersion.effective_from, m.HabitVersion.id)
        ):
            versions[v.habit_id].append(v)
    infos: dict[int, HabitInfo] = {}
    domain: list[t.Habit] = []
    for h in habit_rows:
        if not versions[h.id]:
            continue
        dh = t.Habit(h.id, user_id, [to_domain_version(v) for v in versions[h.id]])
        domain.append(dh)
        infos[h.id] = HabitInfo(h, dh, versions[h.id])
    entries = [
        t.Entry(e.habit_id, e.local_date, e.state)
        for e in s.execute(
            select(m.Entry.habit_id, m.Entry.local_date, m.Entry.state).where(
                m.Entry.user_id == user_id,
                *([m.Entry.local_date >= since] if since else []),
            )
        )
    ]
    pauses = [
        t.Pause(p.start_date, p.end_date, p.habit_id)
        for p in s.scalars(
            select(m.Pause).where(m.Pause.user_id == user_id, m.Pause.deleted_at.is_(None))
        )
    ]
    confs = [
        t.Confirmation(c.habit_id, c.period_start)
        for c in s.scalars(
            select(m.Confirmation).where(
                m.Confirmation.user_id == user_id,
                *([m.Confirmation.period_start >= since] if since else []),
            )
        )
    ]
    return Loaded(Facts(domain, entries, pauses, confs, today, week_start), infos)
