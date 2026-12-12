"""Habit CRUD with immutable, effective-dated versions."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import models as m
from app.db import utcnow
from app.domain.dates import next_period_start
from app.domain.types import FLEX_KIND
from app.services.errors import NotFound, ServiceError
from app.services.loader import weekday_bits

STAGES = {"building": "Budowanie", "stabilizing": "Utrwalanie", "maintaining": "Podtrzymywanie"}
PRIORITIES = {
    1: "Opcjonalny",
    2: "Przydatny",
    3: "Ważny",
    4: "Bardzo ważny",
    5: "Fundamentalny",
}
SCHEDULE_LABELS = {
    "daily": "Codziennie",
    "weekdays": "W wybrane dni tygodnia",
    "weekly": "N razy w tygodniu",
    "monthly": "N razy w miesiącu",
}
TEMPLATES: dict[str, dict] = {
    "meditation": dict(
        name="Medytacja",
        category="Umysł",
        identity="Jestem uważny",
        minimum_text="1 minuta",
        full_text="15 minut",
        trigger="Po porannej kawie",
        fallback="Jeśli nie rano, to przed snem",
        weight=4,
    ),
    "journaling": dict(
        name="Dziennik",
        category="Umysł",
        identity="Jestem osobą, która pisze",
        minimum_text="1 zdanie",
        full_text="10 minut",
        trigger="Po kolacji",
        fallback="Jeśli zabraknie czasu, to jedno zdanie w telefonie",
        weight=3,
    ),
    "reading": dict(
        name="Czytanie",
        category="Umysł",
        identity="Jestem czytelnikiem",
        minimum_text="1 strona",
        full_text="20 minut",
        trigger="Po położeniu się do łóżka",
        fallback="Jeśli jestem zmęczony, to jedna strona",
        weight=3,
    ),
    "exercise": dict(
        name="Trening",
        category="Ciało",
        identity="Jestem osobą aktywną",
        minimum_text="5 minut rozruchu",
        full_text="Pełny trening",
        schedule="weekly",
        target_n=3,
        trigger="Po pracy, zanim usiądę",
        weight=4,
        fallback="Jeśli pada, to trening w domu",
    ),
    "walking": dict(
        name="Spacer",
        category="Ciało",
        identity="Jestem osobą w ruchu",
        minimum_text="Wyjście przed dom",
        full_text="30 minut",
        trigger="Po obiedzie",
        fallback="Jeśli pada, to spacer po schodach",
        weight=3,
    ),
    "deep_work": dict(
        name="Głęboka praca",
        category="Praca",
        identity="Jestem osobą skupioną",
        minimum_text="10 minut bez rozpraszaczy",
        full_text="90 minut",
        schedule="weekdays",
        weekdays=[0, 1, 2, 3, 4],
        trigger="Po włączeniu komputera",
        fallback="Jeśli zebranie, to blok po południu",
        weight=4,
    ),
    "language": dict(
        name="Nauka języka",
        category="Rozwój",
        identity="Jestem uczniem języka",
        minimum_text="1 fiszka",
        full_text="15 minut",
        trigger="Po śniadaniu",
        fallback="Jeśli nie rano, to w drodze",
        weight=3,
    ),
    "sleep": dict(
        name="Rutyna snu",
        category="Ciało",
        identity="Jestem osobą wypoczętą",
        minimum_text="Telefon odłożony o stałej porze",
        full_text="Cała wieczorna rutyna",
        trigger="Po umyciu zębów",
        fallback="Jeśli późno, to samo odłożenie telefonu",
        weight=4,
    ),
    "creative": dict(
        name="Praktyka twórcza",
        category="Rozwój",
        identity="Jestem twórcą",
        minimum_text="5 minut",
        full_text="45 minut",
        schedule="weekly",
        target_n=3,
        trigger="Po kolacji",
        fallback="Jeśli brak pomysłu, to szkic lub notatka",
        weight=3,
    ),
}


@dataclass
class HabitForm:
    name: str = ""
    description: str = ""
    category: str = ""
    stage: str = "building"
    weight: int = 3
    schedule: str = "daily"
    weekdays: list[int] = field(default_factory=list)
    target_n: int = 1
    min_credit_pct: int = 50
    minimum_text: str = ""
    full_text: str = ""
    measure_unit: str = ""
    min_threshold: float | None = None
    full_threshold: float | None = None
    identity: str = ""
    motivation: str = ""
    trigger: str = ""
    context: str = ""
    obstacle: str = ""
    fallback: str = ""
    visibility: str = "shared"
    common_habit_id: int | None = None
    common_name: str = ""
    goal_ids: list[int] = field(default_factory=list)
    template_key: str = ""
    start_date: date | None = None  # only used when creating (backfill)

    def validate(self) -> list[str]:
        errs: list[str] = []
        self.name = self.name.strip()
        if not self.name or len(self.name) > 80:
            errs.append("Nazwa jest wymagana (do 80 znaków).")
        if self.stage not in STAGES:
            errs.append("Nieprawidłowy etap.")
        if self.schedule not in SCHEDULE_LABELS:
            errs.append("Nieprawidłowy harmonogram.")
        if not 1 <= self.weight <= 5:
            errs.append("Priorytet musi być od 1 do 5.")
        if self.schedule == "weekdays" and not self.weekdays:
            errs.append("Wybierz co najmniej jeden dzień tygodnia.")
        if any(not 0 <= d <= 6 for d in self.weekdays):
            errs.append("Nieprawidłowy dzień tygodnia.")
        if self.schedule == "weekly" and not 1 <= self.target_n <= 7:
            errs.append("Cel tygodniowy: od 1 do 7 razy.")
        if self.schedule == "monthly" and not 1 <= self.target_n <= 31:
            errs.append("Cel miesięczny: od 1 do 31 razy.")
        if not 10 <= self.min_credit_pct <= 90:
            errs.append("Zaliczenie minimum: od 10% do 90%.")
        if self.visibility not in ("shared", "private"):
            errs.append("Nieprawidłowa widoczność.")
        for label, val, cap in (
            ("Opis", self.description, 1000),
            ("Motywacja", self.motivation, 1000),
            ("Minimum", self.minimum_text, 160),
            ("Cel", self.full_text, 160),
            ("Wyzwalacz", self.trigger, 200),
            ("Kontekst", self.context, 200),
            ("Przeszkoda", self.obstacle, 200),
            ("Plan awaryjny", self.fallback, 200),
            ("Tożsamość", self.identity, 160),
            ("Kategoria", self.category, 40),
        ):
            if len(val) > cap:
                errs.append(f"{label}: maksymalnie {cap} znaków.")
        if (
            self.min_threshold is not None
            and self.full_threshold is not None
            and self.min_threshold > self.full_threshold
        ):
            errs.append("Próg minimum nie może być wyższy niż próg celu.")
        return errs


def _version_values(f: HabitForm) -> dict:
    return dict(
        name=f.name.strip(),
        description=f.description.strip(),
        category=f.category.strip(),
        stage=f.stage,
        weight=f.weight,
        schedule=f.schedule,
        weekdays=weekday_bits(f.weekdays) if f.schedule == "weekdays" else 0,
        target_n=f.target_n if f.schedule in FLEX_KIND else 1,
        min_credit=f.min_credit_pct / 100.0,
        minimum_text=f.minimum_text.strip(),
        full_text=f.full_text.strip(),
        measure_unit=f.measure_unit.strip() or None,
        min_threshold=f.min_threshold,
        full_threshold=f.full_threshold,
        identity=f.identity.strip(),
        motivation=f.motivation.strip(),
        trigger=f.trigger.strip(),
        context=f.context.strip(),
        obstacle=f.obstacle.strip(),
        fallback=f.fallback.strip(),
        visibility=f.visibility,
    )


SCORING_FIELDS = ("schedule", "weekdays", "target_n", "weight", "min_credit", "active")


def form_from_version(v: m.HabitVersion, habit: m.Habit, goal_ids: list[int]) -> HabitForm:
    return HabitForm(
        name=v.name,
        description=v.description,
        category=v.category,
        stage=v.stage,
        weight=v.weight,
        schedule=v.schedule,
        weekdays=[i for i in range(7) if v.weekdays >> i & 1],
        target_n=v.target_n,
        min_credit_pct=round(v.min_credit * 100),
        minimum_text=v.minimum_text,
        full_text=v.full_text,
        measure_unit=v.measure_unit or "",
        min_threshold=v.min_threshold,
        full_threshold=v.full_threshold,
        identity=v.identity,
        motivation=v.motivation,
        trigger=v.trigger,
        context=v.context,
        obstacle=v.obstacle,
        fallback=v.fallback,
        visibility=v.visibility,
        common_habit_id=habit.common_habit_id,
        goal_ids=goal_ids,
        template_key=habit.template_key or "",
    )


def _link_goals(s: Session, user_id: int, habit_id: int, goal_ids: list[int]) -> None:
    s.execute(delete(m.HabitGoal).where(m.HabitGoal.habit_id == habit_id))
    if goal_ids:
        owned = set(
            s.scalars(select(m.Goal.id).where(m.Goal.user_id == user_id, m.Goal.id.in_(goal_ids)))
        )
        for gid in owned:
            s.add(m.HabitGoal(habit_id=habit_id, goal_id=gid))


def _resolve_common(
    s: Session, user_id: int, f: HabitForm, habit_id: int | None = None
) -> int | None:
    """Explicit link to a common habit (an existing one, or a new one created by name)."""
    name = f.common_name.strip()[:80]
    c: m.CommonHabit | None
    if name:
        # A name that already exists links to it instead of silently creating an unlinked twin.
        c = s.scalar(select(m.CommonHabit).where(func.lower(m.CommonHabit.name) == name.lower()))
        if c is None:
            c = m.CommonHabit(name=name, created_by=user_id)
            s.add(c)
            s.flush()
            return c.id
    elif not f.common_habit_id:
        return None
    else:
        c = s.get(m.CommonHabit, f.common_habit_id)
    if c is None:
        raise ServiceError("Nie ma takiego wspólnego nawyku.")
    clash = s.scalar(
        select(m.Habit.id).where(
            m.Habit.user_id == user_id,
            m.Habit.common_habit_id == c.id,
            m.Habit.archived_at.is_(None),
            m.Habit.id != (habit_id or -1),
        )
    )
    if clash is not None:
        raise ServiceError("Masz już aktywny nawyk powiązany z tym wspólnym nawykiem.")
    return c.id


def create_habit(s: Session, user_id: int, f: HabitForm, today: date) -> m.Habit:
    errs = f.validate()
    if errs:
        raise ServiceError(" ".join(errs))
    habit = m.Habit(
        user_id=user_id,
        template_key=f.template_key or None,
        common_habit_id=_resolve_common(s, user_id, f),
    )
    s.add(habit)
    s.flush()
    start = f.start_date or today
    if start > today or start < today - timedelta(days=800):
        raise ServiceError(
            "Data startu musi być z przeszłości (do ok. 2 lat wstecz) lub dzisiejsza."
        )
    s.add(
        m.HabitVersion(habit_id=habit.id, effective_from=start, active=True, **_version_values(f))
    )
    _link_goals(s, user_id, habit.id, f.goal_ids)
    return habit


def get_owned(s: Session, user_id: int, habit_id: int) -> m.Habit:
    h = s.get(m.Habit, habit_id)
    if h is None or h.user_id != user_id:
        raise NotFound("Nie znaleziono nawyku.")
    return h


def latest_version(s: Session, habit_id: int) -> m.HabitVersion:
    return s.scalars(
        select(m.HabitVersion)
        .where(m.HabitVersion.habit_id == habit_id)
        .order_by(m.HabitVersion.effective_from.desc(), m.HabitVersion.id.desc())
        .limit(1)
    ).one()


def version_in_force(s: Session, habit_id: int, d: date) -> m.HabitVersion | None:
    return s.scalars(
        select(m.HabitVersion)
        .where(m.HabitVersion.habit_id == habit_id, m.HabitVersion.effective_from <= d)
        .order_by(m.HabitVersion.effective_from.desc(), m.HabitVersion.id.desc())
        .limit(1)
    ).first()


def effective_date_for_change(cur: m.HabitVersion, new: dict, today: date, week_start: int) -> date:
    """Apply edits prospectively; flexible quota rules change at the next quota boundary.

    A fixed schedule edit takes effect today. When either the old or the new schedule is a
    weekly/monthly quota and a scoring rule changes, the change starts at the next boundary
    of every quota involved, so a running quota is never judged by two rule sets.
    """
    changed = any(getattr(cur, k) != new[k] for k in SCORING_FIELDS if k in new)
    if not changed:
        return today
    kinds = {
        FLEX_KIND[x] for x in (cur.schedule, new.get("schedule", cur.schedule)) if x in FLEX_KIND
    }
    if not kinds:
        return today
    return max(next_period_start(k, today, week_start) for k in kinds)


def edit_habit(
    s: Session, user_id: int, habit: m.Habit, f: HabitForm, today: date, week_start: int = 0
) -> tuple[m.HabitVersion, date]:
    """Create new version(s). Returns the final version and the date it takes effect."""
    errs = f.validate()
    if errs:
        raise ServiceError(" ".join(errs))
    cur = version_in_force(s, habit.id, today) or latest_version(s, habit.id)
    base_active = latest_version(s, habit.id).active
    new = _version_values(f)
    new["active"] = base_active
    eff = effective_date_for_change(cur, new, today, week_start)
    # Pending future versions never governed any day; replace them with the new intent.
    s.execute(
        delete(m.HabitVersion).where(
            m.HabitVersion.habit_id == habit.id, m.HabitVersion.effective_from > today
        )
    )
    if eff > today:
        keep = {k: getattr(cur, k) for k in SCORING_FIELDS}
        interim = {**new, **keep}
        s.add(m.HabitVersion(habit_id=habit.id, effective_from=today, **interim))
    final = m.HabitVersion(habit_id=habit.id, effective_from=eff, **new)
    s.add(final)
    habit.common_habit_id = _resolve_common(s, user_id, f, habit.id)
    _link_goals(s, user_id, habit.id, f.goal_ids)
    s.flush()
    return final, eff


def set_active(s: Session, habit: m.Habit, active: bool, today: date) -> None:
    """Archive/restore by appending a version; history, entries and scores are untouched."""
    cur = latest_version(s, habit.id)
    values = {
        c.name: getattr(cur, c.name)
        for c in m.HabitVersion.__table__.columns
        if c.name not in ("id", "created_at", "effective_from", "active")
    }
    s.execute(
        delete(m.HabitVersion).where(
            m.HabitVersion.habit_id == habit.id, m.HabitVersion.effective_from > today
        )
    )
    s.add(m.HabitVersion(effective_from=today, active=active, **values))
    habit.archived_at = None if active else utcnow()
