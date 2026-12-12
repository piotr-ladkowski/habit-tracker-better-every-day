"""Builders for domain tests."""

from __future__ import annotations

from datetime import date, timedelta

from app.domain.schedule import Facts
from app.domain.types import (
    DAILY,
    FULL,
    Entry,
    Habit,
    HabitVersion,
)

_vid = [0]


def version(
    habit_id=1,
    frm=date(2025, 1, 1),
    schedule=DAILY,
    weight=3,
    weekdays=(),
    n=1,
    min_credit=0.5,
    active=True,
) -> HabitVersion:
    _vid[0] += 1
    return HabitVersion(
        _vid[0], habit_id, frm, weight, schedule, frozenset(weekdays), n, min_credit, active
    )


def habit(hid=1, versions=None, owner=1, **kw) -> Habit:
    return Habit(hid, owner, versions or [version(hid, **kw)])


def entries(hid: int, start: date, states: list[str | None]) -> list[Entry]:
    return [Entry(hid, start + timedelta(days=i), s) for i, s in enumerate(states) if s]


def facts(habits, ents=(), today=date(2025, 3, 31), pauses=(), confs=(), week_start=0) -> Facts:
    return Facts(list(habits), list(ents), list(pauses), list(confs), today, week_start)


def all_full(hid, start, days):
    return entries(hid, start, [FULL] * days)
