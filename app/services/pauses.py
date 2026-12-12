"""Planned pauses (illness, travel, recovery). Never a silent way to erase a past miss."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.db import utcnow
from app.domain.dates import daterange, period_containing
from app.domain.schedule import Facts, day_class, quota_for_period
from app.domain.types import FIXED_SCHEDULES, FLEX_KIND, MISSED, Pause
from app.services import habits as habit_svc
from app.services.errors import NotFound, ServiceError
from app.services.loader import load_user

MAX_PAUSE_DAYS = 120


@dataclass
class PausePreviewLine:
    habit_id: int
    name: str
    text: str


@dataclass
class PausePreview:
    start: date
    end: date
    days: int
    lines: list[PausePreviewLine]
    retroactive: bool
    misses_covered: int  # explicit Missed entries that would stop counting


def _validate(start: date, end: date) -> None:
    if end < start:
        raise ServiceError("Koniec pauzy nie może być przed jej początkiem.")
    if (end - start).days + 1 > MAX_PAUSE_DAYS:
        raise ServiceError(f"Pauza może trwać najwyżej {MAX_PAUSE_DAYS} dni.")


def preview(
    s: Session,
    user_id: int,
    habit_id: int | None,
    start: date,
    end: date,
    today: date,
    week_start: int,
) -> PausePreview:
    """Effective dates and resulting targets, shown *before* anything is saved."""
    _validate(start, end)
    if habit_id is not None:
        habit_svc.get_owned(s, user_id, habit_id)
    loaded = load_user(s, user_id, today, week_start)
    before = loaded.facts
    after = Facts(
        before.habits,
        before.entries,
        [*before.pauses, Pause(start, end, habit_id)],
        before.confirmations,
        today,
        week_start,
    )
    lines: list[PausePreviewLine] = []
    misses = 0
    for hid, info in loaded.habits.items():
        if habit_id is not None and hid != habit_id:
            continue
        v = info.current(max(start, today) if end >= today else end)
        name = v.name
        fixed_days = 0
        for d in daterange(start, end):
            dv = info.domain.version_at(d)
            if day_class(dv, d) == "fixed" and not before.paused(hid, d):
                fixed_days += 1
                if before.state_on(hid, d) == MISSED:
                    misses += 1
        parts: list[str] = []
        if fixed_days:
            parts.append(f"{fixed_days} {_dni(fixed_days)} wypada z harmonogramu")
        for sched, kind in FLEX_KIND.items():
            seen: set[date] = set()
            for d in daterange(start, end):
                p = period_containing(kind, d, week_start)
                if p.start in seen:
                    continue
                seen.add(p.start)
                q0 = quota_for_period(before, info.domain, p, sched)
                q1 = quota_for_period(after, info.domain, p, sched)
                if q0 and q1 and q0.target != q1.target:
                    label = "tydzień" if kind == "week" else "miesiąc"
                    parts.append(
                        f"cel w okresie {p.start.strftime('%d.%m')}–{p.end.strftime('%d.%m')} "
                        f"({label}): z {q0.target} na {q1.target}"
                    )
        if parts:
            lines.append(PausePreviewLine(hid, name, "; ".join(parts)))
    return PausePreview(start, end, (end - start).days + 1, lines, start < today, misses)


def _dni(n: int) -> str:
    return "dzień" if n == 1 else "dni"


def create(
    s: Session,
    user_id: int,
    habit_id: int | None,
    start: date,
    end: date,
    reason: str,
    today: date,
    week_start: int,
    confirm_retroactive: bool,
) -> m.Pause:
    pv = preview(s, user_id, habit_id, start, end, today, week_start)
    if pv.retroactive and not confirm_retroactive:
        raise ServiceError(
            "Pauza obejmuje dni z przeszłości. Zaznacz potwierdzenie, że to świadoma "
            "korekta historii."
        )
    p = m.Pause(
        user_id=user_id,
        habit_id=habit_id,
        start_date=start,
        end_date=end,
        reason=reason.strip()[:120],
        retroactive=pv.retroactive,
    )
    s.add(p)
    if pv.retroactive:  # explicit, audited; never silent
        s.add(
            m.AuditLog(
                user_id=user_id,
                action="pause.retroactive",
                detail={
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "habit_id": habit_id,
                    "misses_covered": pv.misses_covered,
                },
            )
        )
    u = s.get(m.User, user_id)
    if u is not None and (u.achievements_dirty_from is None or start < u.achievements_dirty_from):
        u.achievements_dirty_from = start
    return p


def delete(s: Session, user_id: int, pause_id: int, today: date) -> None:
    p = s.get(m.Pause, pause_id)
    if p is None or p.user_id != user_id or p.deleted_at is not None:
        raise NotFound("Nie znaleziono pauzy.")
    p.deleted_at = utcnow()
    if p.start_date < today:
        s.add(
            m.AuditLog(
                user_id=user_id,
                action="pause.removed",
                detail={
                    "start": p.start_date.isoformat(),
                    "end": p.end_date.isoformat(),
                    "habit_id": p.habit_id,
                },
            )
        )
    u = s.get(m.User, user_id)
    if u is not None and (
        u.achievements_dirty_from is None or p.start_date < u.achievements_dirty_from
    ):
        u.achievements_dirty_from = p.start_date


def list_active(s: Session, user_id: int) -> list[m.Pause]:
    return list(
        s.scalars(
            select(m.Pause)
            .where(m.Pause.user_id == user_id, m.Pause.deleted_at.is_(None))
            .order_by(m.Pause.start_date.desc())
        )
    )


__all__ = ["FIXED_SCHEDULES", "create", "delete", "list_active", "preview"]
