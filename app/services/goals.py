"""Goals, milestones and progress history (independent from habit scoring)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.db import utcnow
from app.domain.goals import (
    BINARY,
    GOAL_KINDS,
    MILESTONE,
    NUMERIC,
    PROJECT,
    QUALITATIVE,
    Progress,
    goal_progress,
    goal_score,
)
from app.services.errors import NotFound, ServiceError

KIND_LABELS = {
    NUMERIC: "Liczbowy (np. przeczytać 12 książek)",
    BINARY: "Tak/nie (zrobione lub nie)",
    PROJECT: "Projekt z kamieniami milowymi",
    MILESTONE: "Kamienie milowe",
    QUALITATIVE: "Jakościowy (własna ocena wg kryteriów)",
}
STATUS_LABELS = {
    "active": "Aktywny",
    "paused": "Wstrzymany",
    "done": "Ukończony",
    "dropped": "Porzucony",
}


@dataclass
class GoalForm:
    title: str = ""
    description: str = ""
    category: str = ""
    motivation: str = ""
    weight: int = 3
    kind: str = NUMERIC
    direction: str = "increase"
    unit: str = ""
    criteria: str = ""
    start_date: date | None = None
    deadline: date | None = None
    initial_value: float | None = None
    current_value: float | None = None
    target_value: float | None = None
    next_action: str = ""
    visibility: str = "private"
    habit_ids: list[int] = field(default_factory=list)

    def validate(self) -> list[str]:
        errs = []
        self.title = self.title.strip()
        if not self.title or len(self.title) > 120:
            errs.append("Tytuł jest wymagany (do 120 znaków).")
        if self.kind not in GOAL_KINDS:
            errs.append("Nieprawidłowy rodzaj celu.")
        if not 1 <= self.weight <= 5:
            errs.append("Waga celu: od 1 do 5.")
        if self.visibility not in ("shared", "private"):
            errs.append("Nieprawidłowa widoczność.")
        if self.direction not in ("increase", "decrease"):
            errs.append("Nieprawidłowy kierunek.")
        if self.kind == NUMERIC:
            if self.initial_value is None or self.target_value is None:
                errs.append("Cel liczbowy wymaga wartości początkowej i docelowej.")
            elif self.initial_value == self.target_value:
                errs.append("Wartość początkowa i docelowa nie mogą być równe.")
            elif (self.direction == "increase") != (self.target_value > self.initial_value):
                errs.append(
                    "Kierunek nie pasuje do wartości: dla spadku cel musi być mniejszy od początku."
                )
        if self.kind == QUALITATIVE and not self.criteria.strip():
            errs.append(
                "Cel jakościowy wymaga zapisanych kryteriów (po czym poznasz, że się udał?)."
            )
        if self.deadline and self.start_date and self.deadline < self.start_date:
            errs.append("Termin nie może być przed startem.")
        for label, val, cap in (
            ("Opis", self.description, 2000),
            ("Motywacja", self.motivation, 2000),
            ("Kryteria", self.criteria, 1000),
            ("Następny krok", self.next_action, 200),
        ):
            if len(val) > cap:
                errs.append(f"{label}: maksymalnie {cap} znaków.")
        return errs


def get_owned(s: Session, user_id: int, goal_id: int) -> m.Goal:
    g = s.get(m.Goal, goal_id)
    if g is None or g.user_id != user_id:
        raise NotFound("Nie znaleziono celu.")
    return g


def get_visible(s: Session, viewer_id: int, goal_id: int) -> m.Goal:
    """A goal the viewer may see: their own, or another person's *shared* goal."""
    g = s.get(m.Goal, goal_id)
    if g is None or (g.user_id != viewer_id and g.visibility != "shared"):
        raise NotFound("Nie znaleziono celu.")
    return g


def _apply(g: m.Goal, f: GoalForm) -> None:
    g.title, g.description, g.category = f.title, f.description.strip(), f.category.strip()
    g.motivation, g.weight, g.kind, g.direction = (
        f.motivation.strip(),
        f.weight,
        f.kind,
        f.direction,
    )
    g.unit, g.criteria = f.unit.strip(), f.criteria.strip()
    g.deadline, g.next_action, g.visibility = f.deadline, f.next_action.strip(), f.visibility
    if f.kind == NUMERIC:
        g.initial_value, g.target_value = f.initial_value, f.target_value
    else:
        g.initial_value = g.target_value = None


def _link_habits(s: Session, user_id: int, goal_id: int, habit_ids: list[int]) -> None:
    from sqlalchemy import delete

    s.execute(delete(m.HabitGoal).where(m.HabitGoal.goal_id == goal_id))
    owned = set(
        s.scalars(
            select(m.Habit.id).where(m.Habit.user_id == user_id, m.Habit.id.in_(habit_ids or [-1]))
        )
    )
    for hid in owned:
        s.add(m.HabitGoal(habit_id=hid, goal_id=goal_id))


def create_goal(
    s: Session, user_id: int, f: GoalForm, today: date, season_id: int | None = None
) -> m.Goal:
    errs = f.validate()
    if errs:
        raise ServiceError(" ".join(errs))
    g = m.Goal(user_id=user_id, start_date=f.start_date or today, season_id=season_id)
    _apply(g, f)
    g.current_value = f.current_value if f.current_value is not None else f.initial_value
    s.add(g)
    s.flush()
    s.add(m.GoalUpdate(goal_id=g.id, local_date=today, value=g.current_value, event="created"))
    _link_habits(s, user_id, g.id, f.habit_ids)
    return g


def update_goal(s: Session, user_id: int, goal_id: int, f: GoalForm) -> m.Goal:
    g = get_owned(s, user_id, goal_id)
    errs = f.validate()
    if errs:
        raise ServiceError(" ".join(errs))
    _apply(g, f)
    _link_habits(s, user_id, g.id, f.habit_ids)
    return g


def record_progress(
    s: Session, user_id: int, goal_id: int, today: date, value: float | None, note: str = ""
) -> m.Goal:
    """Append to the progress history. Numeric: current value; qualitative: 0..100 assessment;
    binary: 1 (done) or 0."""
    g = get_owned(s, user_id, goal_id)
    if len(note) > 1000:
        raise ServiceError("Notatka jest za długa.")
    if g.kind in (NUMERIC, QUALITATIVE, BINARY):
        if value is None:
            raise ServiceError("Podaj wartość.")
        if g.kind == QUALITATIVE and not 0 <= value <= 100:
            raise ServiceError("Ocena: od 0 do 100%.")
        if g.kind == BINARY and value not in (0, 1):
            raise ServiceError("Wartość dla celu tak/nie to 0 lub 1.")
        g.current_value = value
    s.add(
        m.GoalUpdate(
            goal_id=g.id, local_date=today, value=value, note=note.strip(), event="progress"
        )
    )
    g.updated_at = utcnow()
    return g


def add_milestone(
    s: Session,
    user_id: int,
    goal_id: int,
    title: str,
    weight: float = 1.0,
    target_date: date | None = None,
) -> m.GoalMilestone:
    g = get_owned(s, user_id, goal_id)
    title = title.strip()
    if not title or len(title) > 120:
        raise ServiceError("Kamień milowy: podaj nazwę (do 120 znaków).")
    if not 0 < weight <= 100:
        raise ServiceError("Waga kamienia milowego: większa od 0.")
    ms = m.GoalMilestone(
        goal_id=g.id,
        title=title,
        weight=weight,
        target_date=target_date,
        position=len(g.milestones),
    )
    s.add(ms)
    s.flush()
    return ms


def toggle_milestone(
    s: Session, user_id: int, goal_id: int, milestone_id: int, today: date
) -> m.GoalMilestone:
    g = get_owned(s, user_id, goal_id)
    ms = s.get(m.GoalMilestone, milestone_id)
    if ms is None or ms.goal_id != g.id:
        raise NotFound("Nie znaleziono kamienia milowego.")
    if ms.done_on is None:
        ms.done_on, ms.done_at = today, utcnow()
        s.add(m.GoalUpdate(goal_id=g.id, local_date=today, note=ms.title, event="milestone_done"))
    else:
        ms.done_on = ms.done_at = None
        s.add(
            m.GoalUpdate(goal_id=g.id, local_date=today, note=ms.title, event="milestone_reopened")
        )
    u = s.get(m.User, user_id)
    if u is not None:
        u.achievements_dirty_from = (
            today if u.achievements_dirty_from is None else min(u.achievements_dirty_from, today)
        )
    return ms


def set_status(s: Session, user_id: int, goal_id: int, status: str, today: date) -> m.Goal:
    if status not in STATUS_LABELS:
        raise ServiceError("Nieprawidłowy status.")
    g = get_owned(s, user_id, goal_id)
    if g.status != status:
        g.status = status
        s.add(m.GoalUpdate(goal_id=g.id, local_date=today, event=f"status_{status}"))
    return g


def progress_of(g: m.Goal) -> Progress:
    last_assessment = g.current_value if g.kind == QUALITATIVE else None
    return goal_progress(
        g.kind,
        direction=g.direction,
        initial=g.initial_value,
        current=g.current_value,
        target=g.target_value,
        milestones=[(x.weight, x.done_on is not None) for x in g.milestones],
        done=(g.status == "done" and g.kind in (PROJECT, MILESTONE, QUALITATIVE))
        or (g.kind == BINARY and (g.current_value or 0) >= 1),
        assessed_percent=last_assessment,
    )


def goal_score_for(goals: list[m.Goal], today: date) -> float | None:
    items = [
        (g.weight, progress_of(g).percent)
        for g in goals
        if g.status == "active" and g.start_date <= today
    ]
    return goal_score(items)
