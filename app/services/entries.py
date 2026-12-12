"""Recording facts: idempotent, conflict-aware writes with a correction history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models as m
from app.db import utcnow
from app.domain.types import ENTRY_STATES, FLEX_KIND, MISSED
from app.services import habits as habit_svc
from app.services.errors import Conflict, NotFound, ServiceError
from app.telemetry import span

MAX_NOTE = 2000


@dataclass
class EntryResult:
    entry: m.Entry | None
    changed: bool  # False for an idempotent repeat (double tap, retry)


def _touch_achievements(s: Session, user_id: int, d: date) -> None:
    u = s.get(m.User, user_id)
    if u is not None and (u.achievements_dirty_from is None or d < u.achievements_dirty_from):
        u.achievements_dirty_from = d


def get_entry(s: Session, habit_id: int, d: date) -> m.Entry | None:
    return s.scalar(select(m.Entry).where(m.Entry.habit_id == habit_id, m.Entry.local_date == d))


def set_entry(
    s: Session,
    user_id: int,
    habit_id: int,
    d: date,
    state: str,
    today: date,
    expected_revision: int | None = None,
    value: float | None = None,
    note: str | None = None,
    note_shared: bool = False,
) -> EntryResult:
    """Record ``state`` for a habit on a local date.

    * future dates are rejected here, not just in the UI
    * repeating the same request is a no-op (double taps, retries)
    * ``expected_revision`` guards against a stale tab overwriting a newer edit
    * the version in force *on that date* is stored, so corrections use the rules of the day
    """
    if state not in ENTRY_STATES:
        raise ServiceError("Nieprawidłowy status wpisu.")
    if d > today:
        raise ServiceError("Nie można zapisać przyszłej daty.")
    if note is not None and len(note) > MAX_NOTE:
        raise ServiceError("Notatka jest za długa.")
    habit = habit_svc.get_owned(s, user_id, habit_id)
    version = habit_svc.version_in_force(s, habit.id, d)
    if version is None or not version.active:
        raise ServiceError("Ten nawyk nie był aktywny w wybranym dniu.")
    if state == MISSED and version.schedule in FLEX_KIND:
        raise ServiceError(
            "Dla celu „N razy” nie zapisuje się pojedynczych pominięć: potwierdź zamknięty okres."
        )

    with span("entry.save"):
        existing = get_entry(s, habit.id, d)
        if existing is not None:
            if expected_revision is not None and existing.revision != expected_revision:
                if existing.state == state and value is None and note is None:
                    return EntryResult(existing, False)  # already what the user wanted
                raise Conflict("Ten wpis zmienił się w międzyczasie. Odświeżyłem widok.")
            if existing.state == state and value is None and note is None:
                return EntryResult(existing, False)
            old = existing.state
            existing.state = state
            existing.version_id = version.id
            if value is not None:
                existing.value = value
            if note is not None:
                existing.note = note or None
                existing.note_shared = note_shared and bool(note)
            existing.revision += 1
            existing.updated_at = utcnow()
            s.add(
                m.EntryEvent(
                    habit_id=habit.id, user_id=user_id, local_date=d, old_state=old, new_state=state
                )
            )
            _touch_achievements(s, user_id, d)
            s.flush()
            return EntryResult(existing, True)

        if expected_revision:  # the client thinks an entry exists, but it was undone elsewhere
            raise Conflict("Ten wpis został cofnięty w międzyczasie. Odświeżyłem widok.")
        entry = m.Entry(
            habit_id=habit.id,
            user_id=user_id,
            local_date=d,
            state=state,
            version_id=version.id,
            value=value,
            note=note or None,
            note_shared=note_shared and bool(note),
        )
        try:
            with s.begin_nested():
                s.add(entry)
                s.flush()
        except IntegrityError:  # a concurrent identical request won the race
            again = get_entry(s, habit.id, d)
            if again is not None and again.state == state:
                return EntryResult(again, False)
            raise Conflict("Ten wpis zmienił się w międzyczasie.") from None
        s.add(
            m.EntryEvent(
                habit_id=habit.id, user_id=user_id, local_date=d, old_state=None, new_state=state
            )
        )
        _touch_achievements(s, user_id, d)
        return EntryResult(entry, True)


def undo_entry(
    s: Session, user_id: int, habit_id: int, d: date, expected_revision: int | None
) -> EntryResult:
    habit_svc.get_owned(s, user_id, habit_id)
    existing = get_entry(s, habit_id, d)
    if existing is None:
        return EntryResult(None, False)  # already undone
    if expected_revision is not None and existing.revision != expected_revision:
        raise Conflict("Ten wpis zmienił się w międzyczasie. Odświeżyłem widok.")
    s.add(
        m.EntryEvent(
            habit_id=habit_id,
            user_id=user_id,
            local_date=d,
            old_state=existing.state,
            new_state=None,
        )
    )
    s.delete(existing)
    _touch_achievements(s, user_id, d)
    s.flush()
    return EntryResult(None, True)


def confirm_period(
    s: Session, user_id: int, habit_id: int, period_start: date, today: date, week_start: int
) -> bool:
    """Owner confirms a *closed* quota period had no further repetitions."""
    from app.domain.dates import period_containing
    from app.services.loader import load_user

    habit_svc.get_owned(s, user_id, habit_id)
    loaded = load_user(s, user_id, today, week_start)
    info = loaded.habits.get(habit_id)
    if info is None:
        raise NotFound()
    found = None
    from app.domain.schedule import quota_for_period

    for sched, kind in FLEX_KIND.items():
        p = period_containing(kind, period_start, week_start)
        if p.start != period_start:
            continue
        q = quota_for_period(loaded.facts, info.domain, p, sched)
        if q is not None:
            found = q
    if found is None or found.target == 0:
        raise ServiceError("Ten okres nie ma celu do potwierdzenia.")
    if found.status == "open":
        raise ServiceError("Okres jeszcze trwa: potwierdzić można dopiero po jego zakończeniu.")
    if found.status == "met":
        return False
    exists = s.scalar(
        select(m.Confirmation).where(
            m.Confirmation.habit_id == habit_id, m.Confirmation.period_start == period_start
        )
    )
    if exists:
        return False
    s.add(m.Confirmation(habit_id=habit_id, user_id=user_id, period_start=period_start))
    _touch_achievements(s, user_id, period_start)
    return True


def remove_confirmation(s: Session, user_id: int, habit_id: int, period_start: date) -> bool:
    habit_svc.get_owned(s, user_id, habit_id)
    c = s.scalar(
        select(m.Confirmation).where(
            m.Confirmation.habit_id == habit_id, m.Confirmation.period_start == period_start
        )
    )
    if c is None:
        return False
    s.delete(c)
    _touch_achievements(s, user_id, period_start)
    return True
