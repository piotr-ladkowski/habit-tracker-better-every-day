"""Goals: outcomes and projects, separate from habits."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app import models as m
from app.deps import Ctx, get_ctx
from app.domain.goals import NUMERIC
from app.routes.common import fragment, parse_optional_float
from app.services import goals as svc
from app.services.errors import ServiceError
from app.ui import render

router = APIRouter()


class GoalFormIn(BaseModel):
    title: str = ""
    description: str = ""
    category: str = ""
    motivation: str = ""
    weight: str = "3"
    kind: str = "numeric"
    direction: str = "increase"
    unit: str = ""
    criteria: str = ""
    start_date: str = ""
    deadline: str = ""
    initial_value: str = ""
    current_value: str = ""
    target_value: str = ""
    next_action: str = ""
    visibility: str = "private"
    habit_ids: list[str] = Field(default_factory=list)

    def to_form(self) -> tuple[svc.GoalForm, list[str]]:
        errs: list[str] = []

        def d(raw: str, label: str) -> date | None:
            if not raw.strip():
                return None
            try:
                return date.fromisoformat(raw.strip())
            except ValueError:
                errs.append(f"{label}: podaj poprawną datę.")
                return None

        def num(raw: str, label: str) -> float | None:
            if not raw.strip():
                return None
            v = parse_optional_float(raw)
            if v is None:
                errs.append(f"{label}: wpisz liczbę.")
            return v

        try:
            weight = int(self.weight)
        except ValueError:
            weight, _ = 3, errs.append("Waga: wpisz liczbę całkowitą.")
        f = svc.GoalForm(
            title=self.title,
            description=self.description,
            category=self.category,
            motivation=self.motivation,
            weight=weight,
            kind=self.kind,
            direction=self.direction,
            unit=self.unit,
            criteria=self.criteria,
            start_date=d(self.start_date, "Start"),
            deadline=d(self.deadline, "Termin"),
            initial_value=num(self.initial_value, "Wartość początkowa"),
            current_value=num(self.current_value, "Wartość bieżąca"),
            target_value=num(self.target_value, "Wartość docelowa"),
            next_action=self.next_action,
            visibility=self.visibility,
            habit_ids=[int(h) for h in self.habit_ids if h.isdigit()],
        )
        return f, errs


def _form_from_goal(s, g: m.Goal) -> svc.GoalForm:
    ids = list(s.scalars(select(m.HabitGoal.habit_id).where(m.HabitGoal.goal_id == g.id)))
    return svc.GoalForm(
        title=g.title,
        description=g.description,
        category=g.category,
        motivation=g.motivation,
        weight=g.weight,
        kind=g.kind,
        direction=g.direction,
        unit=g.unit,
        criteria=g.criteria,
        start_date=g.start_date,
        deadline=g.deadline,
        initial_value=g.initial_value,
        current_value=g.current_value,
        target_value=g.target_value,
        next_action=g.next_action,
        visibility=g.visibility,
        habit_ids=ids,
    )


def _habit_choices(s, user_id: int):
    rows = s.execute(
        select(m.Habit.id, m.HabitVersion.name)
        .join(m.HabitVersion, m.HabitVersion.habit_id == m.Habit.id)
        .where(m.Habit.user_id == user_id, m.Habit.archived_at.is_(None))
        .order_by(m.HabitVersion.effective_from, m.HabitVersion.id)
    )
    names: dict[int, str] = {}
    for hid, name in rows:
        names[hid] = name  # last (latest) version wins
    return sorted(names.items(), key=lambda kv: kv[1].lower())


@router.get("/goals")
def goals_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        mine = list(
            s.scalars(
                select(m.Goal)
                .where(m.Goal.user_id == ctx.user.id)
                .order_by(m.Goal.status, m.Goal.weight.desc(), m.Goal.title)
            )
        )
        theirs = []
        if ctx.friend:
            theirs = list(
                s.scalars(
                    select(m.Goal)
                    .where(
                        m.Goal.user_id == ctx.friend.id,
                        m.Goal.visibility == "shared",
                        m.Goal.status == "active",
                    )
                    .order_by(m.Goal.weight.desc(), m.Goal.title)
                )
            )
        rows = [(g, svc.progress_of(g)) for g in mine]
        their_rows = [(g, svc.progress_of(g)) for g in theirs]
        score = svc.goal_score_for(mine, ctx.today)
    return render(
        request,
        "goals.html",
        ctx,
        nav="goals",
        rows=rows,
        their_rows=their_rows,
        score=score,
        statuses=svc.STATUS_LABELS,
    )


@router.get("/goals/new")
def new_goal(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        habits = _habit_choices(s, ctx.user.id)
    return render(
        request,
        "goal_form.html",
        ctx,
        nav="goals",
        f=svc.GoalForm(),
        errors=[],
        goal=None,
        kinds=svc.KIND_LABELS,
        habits=habits,
    )


@router.post("/goals")
def create_goal(request: Request, data: Annotated[GoalFormIn, Form()], ctx: Ctx = Depends(get_ctx)):
    form, errs = data.to_form()
    if not errs:
        try:
            with ctx.db.write() as s:
                g = svc.create_goal(s, ctx.user.id, form, ctx.today)
                gid = g.id
            return RedirectResponse(f"/goals/{gid}", status_code=303)
        except ServiceError as exc:
            errs = [exc.message]
    with ctx.db.read() as s:
        habits = _habit_choices(s, ctx.user.id)
    return render(
        request,
        "goal_form.html",
        ctx,
        status=422,
        nav="goals",
        f=form,
        errors=errs,
        goal=None,
        kinds=svc.KIND_LABELS,
        habits=habits,
    )


def _detail_ctx(s, ctx: Ctx, goal_id: int):
    g = svc.get_visible(s, ctx.user.id, goal_id)
    owner = g.user_id == ctx.user.id
    prog = svc.progress_of(g)
    linked = []
    if owner:
        linked = [
            n
            for hid, n in _habit_choices(s, ctx.user.id)
            if hid
            in set(s.scalars(select(m.HabitGoal.habit_id).where(m.HabitGoal.goal_id == g.id)))
        ]
    return g, owner, prog, linked


@router.get("/goals/{goal_id}")
def goal_page(request: Request, goal_id: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        g, owner, prog, linked = _detail_ctx(s, ctx, goal_id)
        form = _form_from_goal(s, g) if owner else None
        habits = _habit_choices(s, ctx.user.id) if owner else []
        updates = list(reversed(g.updates))[:30]
        _ = g.milestones
    return render(
        request,
        "goal_detail.html",
        ctx,
        nav="goals",
        g=g,
        owner=owner,
        prog=prog,
        linked=linked,
        f=form,
        errors=[],
        kinds=svc.KIND_LABELS,
        habits=habits,
        updates=updates,
        statuses=svc.STATUS_LABELS,
        NUMERIC=NUMERIC,
    )


@router.post("/goals/{goal_id}")
def update_goal(
    request: Request, goal_id: int, data: Annotated[GoalFormIn, Form()], ctx: Ctx = Depends(get_ctx)
):
    form, errs = data.to_form()
    if not errs:
        try:
            with ctx.db.write() as s:
                svc.update_goal(s, ctx.user.id, goal_id, form)
            return RedirectResponse(f"/goals/{goal_id}", status_code=303)
        except ServiceError as exc:
            errs = [exc.message]
    with ctx.db.read() as s:
        g, owner, prog, linked = _detail_ctx(s, ctx, goal_id)
        habits = _habit_choices(s, ctx.user.id)
        updates = list(reversed(g.updates))[:30]
        _ = g.milestones
    return render(
        request,
        "goal_detail.html",
        ctx,
        status=422,
        nav="goals",
        g=g,
        owner=owner,
        prog=prog,
        linked=linked,
        f=form,
        errors=errs,
        kinds=svc.KIND_LABELS,
        habits=habits,
        updates=updates,
        statuses=svc.STATUS_LABELS,
        NUMERIC=NUMERIC,
    )


def _progress_fragment(
    request, ctx, goal_id: int, message: str | None = None, status=200, headers=None
):
    with ctx.db.read() as s:
        g, owner, prog, _ = _detail_ctx(s, ctx, goal_id)
        _ = g.milestones
        return fragment(
            request,
            "partials/goal_progress.html",
            ctx,
            status=status,
            headers=headers,
            g=g,
            owner=owner,
            prog=prog,
            message=message,
            NUMERIC=NUMERIC,
        )


@router.post("/goals/{goal_id}/progress")
def goal_progress_update(
    request: Request,
    goal_id: int,
    value: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    ctx: Ctx = Depends(get_ctx),
):
    v = parse_optional_float(value)
    if value.strip() and v is None:
        raise ServiceError("Wartość musi być liczbą.")
    with ctx.db.write() as s:
        svc.record_progress(s, ctx.user.id, goal_id, ctx.today, v, note)
    return _progress_fragment(request, ctx, goal_id, "Zapisano postęp.")


@router.post("/goals/{goal_id}/milestones")
def goal_add_milestone(
    request: Request,
    goal_id: int,
    title: Annotated[str, Form()],
    weight: Annotated[str, Form()] = "1",
    ctx: Ctx = Depends(get_ctx),
):
    w = parse_optional_float(weight) or 1.0
    with ctx.db.write() as s:
        svc.add_milestone(s, ctx.user.id, goal_id, title, w)
    return _progress_fragment(request, ctx, goal_id, "Dodano kamień milowy.")


@router.post("/goals/{goal_id}/milestones/{milestone_id}/toggle")
def goal_toggle_milestone(
    request: Request, goal_id: int, milestone_id: int, ctx: Ctx = Depends(get_ctx)
):
    with ctx.db.write() as s:
        svc.toggle_milestone(s, ctx.user.id, goal_id, milestone_id, ctx.today)
    return _progress_fragment(request, ctx, goal_id, "Zapisano.")


@router.post("/goals/{goal_id}/status")
def goal_status(goal_id: int, status: Annotated[str, Form()], ctx: Ctx = Depends(get_ctx)):
    with ctx.db.write() as s:
        svc.set_status(s, ctx.user.id, goal_id, status, ctx.today)
    return RedirectResponse(f"/goals/{goal_id}", status_code=303)
