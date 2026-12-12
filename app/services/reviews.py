"""Weekly review: scores, unresolved evidence and optional reflection prompts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.domain.dates import Period, daterange, period_containing
from app.domain.schedule import FIXED, day_class, quota_periods_ending_in
from app.domain.types import MISSED
from app.services import entries as entry_svc
from app.services.errors import ServiceError
from app.services.loader import Loaded

PROMPTS = [
    ("went_well", "Co poszło dobrze?"),
    ("proud", "Z czego jestem dumny/dumna?"),
    ("got_in_way", "Co mi przeszkodziło?"),
    ("goals_meaningful", "Czy moje cele nadal mają dla mnie sens?"),
    ("change", "Co zmienię?"),
    ("top_priority", "Najważniejszy priorytet na przyszły tydzień"),
    ("make_easier", "Jak mogę ułatwić najtrudniejszy nawyk?"),
    ("appreciated", "Co doceniam w postępach przyjaciela?"),
    ("help_each_other", "Jak możemy sobie pomóc?"),
]
PROMPT_KEYS = {k for k, _ in PROMPTS}
ASSESSMENT_EVERY_DAYS = 28


@dataclass
class UnresolvedDay:
    habit_id: int
    name: str
    day: date


@dataclass
class UnresolvedQuota:
    habit_id: int
    name: str
    period: Period
    counted: int
    target: int


@dataclass
class Unresolved:
    days: list[UnresolvedDay] = field(default_factory=list)
    quotas: list[UnresolvedQuota] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.days and not self.quotas


def unresolved_for(loaded: Loaded, start: date, end: date) -> Unresolved:
    """Evidence still missing in [start, end] (only closed days/periods; never today)."""
    facts = loaded.facts
    out = Unresolved()
    last = min(end, facts.today - timedelta(days=1))
    for hid, info in loaded.habits.items():
        for d in daterange(max(start, info.domain.first_day or start), last):
            dv = info.domain.version_at(d)
            if (
                day_class(dv, d) == FIXED
                and not facts.paused(hid, d)
                and facts.state_on(hid, d) is None
            ):
                out.days.append(UnresolvedDay(hid, info.at(d).name, d))
        for q in quota_periods_ending_in(facts, info.domain, start, end):
            if q.status == "incomplete":
                out.quotas.append(
                    UnresolvedQuota(
                        hid,
                        info.at(q.period.start).name
                        if info.at(q.period.start)
                        else info.latest().name,
                        q.period,
                        q.counted,
                        q.target,
                    )
                )
    out.days.sort(key=lambda x: (x.day, x.name))
    return out


def resolve_days_as_missed(
    s: Session, user_id: int, items: list[tuple[int, date]], today: date
) -> int:
    """Explicitly record Missed for unlogged days. The owner chooses; nothing is automatic."""
    n = 0
    for hid, d in items:
        if entry_svc.get_entry(s, hid, d) is None:
            entry_svc.set_entry(s, user_id, hid, d, MISSED, today)
            n += 1
    return n


def get_review(s: Session, user_id: int, week_start: date) -> m.Review | None:
    return s.scalar(
        select(m.Review).where(m.Review.user_id == user_id, m.Review.week_start == week_start)
    )


def save_review(
    s: Session,
    user_id: int,
    week_start: date,
    answers: dict[str, str],
    shared: bool,
    complete: bool,
) -> m.Review:
    clean = {}
    for k, v in answers.items():
        if k in PROMPT_KEYS and v.strip():
            if len(v) > 2000:
                raise ServiceError("Odpowiedź jest za długa (do 2000 znaków).")
            clean[k] = v.strip()
    r = get_review(s, user_id, week_start)
    if r is None:
        r = m.Review(user_id=user_id, week_start=week_start)
        s.add(r)
    if r.status == "done" and not complete:
        raise ServiceError(
            "Ten przegląd jest już zakończony. Możesz go poprawić i zapisać ponownie jako zakończony."
        )
    r.answers, r.shared = clean, shared
    if complete:
        from app.db import utcnow

        r.status, r.completed_at = "done", utcnow()
    else:
        r.status = "draft"
    s.flush()
    return r


def due_assessments(s: Session, loaded: Loaded, today: date) -> list[tuple[int, str]]:
    """Habits still being built or stabilised that have not had an automaticity check lately."""
    out = []
    for hid, info in loaded.habits.items():
        cur = info.current(today)
        if info.row.archived_at or not cur.active or cur.stage == "maintaining":
            continue
        if info.domain.first_day and (today - info.domain.first_day).days < 21:
            continue
        last = s.scalar(
            select(m.Assessment.local_date)
            .where(m.Assessment.habit_id == hid)
            .order_by(m.Assessment.local_date.desc())
            .limit(1)
        )
        if last is None or (today - last).days >= ASSESSMENT_EVERY_DAYS:
            out.append((hid, cur.name))
    return out


def save_assessment(
    s: Session, user_id: int, habit_id: int, today: date, remembers: int, natural: int, effort: int
) -> m.Assessment:
    from app.services import habits as habit_svc

    habit_svc.get_owned(s, user_id, habit_id)
    for v in (remembers, natural, effort):
        if not 1 <= v <= 5:
            raise ServiceError("Skala od 1 do 5.")
    a = m.Assessment(
        user_id=user_id,
        habit_id=habit_id,
        local_date=today,
        remembers=remembers,
        natural=natural,
        effort=effort,
    )
    s.add(a)
    return a


__all__ = ["PROMPTS", "Period", "period_containing"]
