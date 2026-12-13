"""Habits: list, create (from templates), edit as a new version, archive, pauses."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app import models as m
from app.deps import Ctx, get_ctx
from app.domain import streaks
from app.domain.schedule import open_quotas
from app.domain.types import FLEX_KIND
from app.links import link_host
from app.routes.common import fragment, parse_optional_float
from app.services import habits as svc
from app.services import pauses as pause_svc
from app.services.errors import NotFound, ServiceError
from app.services.loader import HabitInfo, load_user
from app.ui import WEEKDAYS_SHORT, render

router = APIRouter(prefix="")


class HabitFormIn(BaseModel):
    """Everything arrives as text; conversion errors are shown on the form, not as a 422."""

    name: str = ""
    description: str = ""
    category: str = ""
    stage: str = "building"
    weight: str = "3"
    schedule: str = "daily"
    weekdays: list[str] = Field(default_factory=list)
    target_n: str = "1"
    min_credit_pct: str = "50"
    minimum_text: str = ""
    full_text: str = ""
    measure_unit: str = ""
    min_threshold: str = ""
    full_threshold: str = ""
    identity: str = ""
    motivation: str = ""
    trigger: str = ""
    context: str = ""
    obstacle: str = ""
    fallback: str = ""
    visibility: str = "shared"
    common_habit_id: str = ""
    common_name: str = ""
    goal_ids: list[str] = Field(default_factory=list)
    template_key: str = ""
    start_date: str = ""
    kind: str = "build"
    icon: str = ""
    icon_custom: str = ""
    link_url: str = ""
    link_label: str = ""

    def to_form(self) -> tuple[svc.HabitForm, list[str]]:
        errs: list[str] = []

        def to_int(raw: str, label: str, default: int) -> int:
            try:
                return int(raw)
            except ValueError:
                errs.append(f"{label}: wpisz liczbę całkowitą.")
                return default

        def to_float(raw: str, label: str) -> float | None:
            if not raw.strip():
                return None
            v = parse_optional_float(raw)
            if v is None:
                errs.append(f"{label}: wpisz liczbę.")
            return v

        f = svc.HabitForm(
            name=self.name,
            description=self.description,
            category=self.category,
            stage=self.stage,
            weight=to_int(self.weight, "Priorytet", 3),
            schedule=self.schedule,
            weekdays=[to_int(w, "Dzień tygodnia", 0) for w in self.weekdays],
            target_n=to_int(self.target_n or "1", "Cel", 1),
            min_credit_pct=to_int(self.min_credit_pct, "Zaliczenie minimum", 50),
            minimum_text=self.minimum_text,
            full_text=self.full_text,
            measure_unit=self.measure_unit,
            min_threshold=to_float(self.min_threshold, "Próg minimum"),
            full_threshold=to_float(self.full_threshold, "Próg celu"),
            identity=self.identity,
            motivation=self.motivation,
            trigger=self.trigger,
            context=self.context,
            obstacle=self.obstacle,
            fallback=self.fallback,
            visibility=self.visibility,
            common_habit_id=int(self.common_habit_id) if self.common_habit_id.isdigit() else None,
            common_name=self.common_name,
            goal_ids=[int(g) for g in self.goal_ids if g.isdigit()],
            template_key=self.template_key,
            kind=self.kind,
            icon=self.icon,
            icon_custom=self.icon_custom,
            link_url=self.link_url,
            link_label=self.link_label,
        )
        if self.start_date.strip():
            try:
                f.start_date = date.fromisoformat(self.start_date.strip())
            except ValueError:
                errs.append("Data startu: podaj poprawną datę.")
        return f, errs


def describe_schedule(v: m.HabitVersion) -> str:
    if v.schedule == "daily":
        return "codziennie"
    if v.schedule == "weekdays":
        return ", ".join(WEEKDAYS_SHORT[i] for i in range(7) if v.weekdays >> i & 1)
    if v.schedule == "weekly":
        return f"{v.target_n} × w tygodniu"
    return f"{v.target_n} × w miesiącu"


def _form_context(s, ctx: Ctx, **extra):
    goals = s.scalars(
        select(m.Goal)
        .where(m.Goal.user_id == ctx.user.id, m.Goal.status.in_(("active", "paused")))
        .order_by(m.Goal.title)
    ).all()
    commons = s.scalars(select(m.CommonHabit).order_by(m.CommonHabit.name)).all()
    return {
        "goals": goals,
        "commons": commons,
        "kinds": svc.KINDS,
        "stages": svc.STAGES,
        "priorities": svc.PRIORITIES,
        "schedules": svc.SCHEDULE_LABELS,
        "templates": svc.TEMPLATES,
        "weekday_labels": WEEKDAYS_SHORT,
        **extra,
    }


@router.get("/habits")
def habits_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        loaded = load_user(
            s, ctx.user.id, ctx.today, ctx.week_start, since=ctx.today - timedelta(days=1)
        )
        active, archived = [], []
        for info in sorted(
            loaded.habits.values(), key=lambda i: (-i.latest().weight, i.latest().name.lower())
        ):
            cur = info.current(ctx.today)
            latest = info.latest()
            entry = {
                "info": info,
                "v": cur,
                "latest": latest,
                "schedule": describe_schedule(latest),
                "pending": latest.effective_from > ctx.today,
                "host": link_host(info.row.link_url) if info.row.link_url else "",
            }
            (archived if info.row.archived_at else active).append(entry)
        pauses = pause_svc.list_active(s, ctx.user.id)
        names = {i.id: i.latest().name for i in loaded.habits.values()}
    return render(
        request,
        "habits.html",
        ctx,
        nav="habits",
        active=active,
        archived=archived,
        templates=svc.TEMPLATES,
        pauses=pauses,
        names=names,
        stages=svc.STAGES,
        priorities=svc.PRIORITIES,
    )


@router.get("/habits/new")
def new_habit_page(request: Request, template: str = "", ctx: Ctx = Depends(get_ctx)):
    base = svc.HabitForm()
    t = svc.TEMPLATES.get(template)
    if t:
        for k, v in t.items():
            setattr(base, k, v)
        base.template_key = template
    with ctx.db.read() as s:
        extra = _form_context(s, ctx)
    return render(
        request,
        "habit_form.html",
        ctx,
        nav="habits",
        f=base,
        errors=[],
        habit=None,
        effective_note=None,
        **extra,
    )


@router.post("/habits")
def create_habit(
    request: Request, data: Annotated[HabitFormIn, Form()], ctx: Ctx = Depends(get_ctx)
):
    form, errs = data.to_form()
    errs = errs + (form.validate() if not errs else [])
    if not errs:
        try:
            with ctx.db.write() as s:
                svc.create_habit(s, ctx.user.id, form, ctx.today)
            return RedirectResponse("/habits", status_code=303)
        except ServiceError as exc:
            errs = [exc.message]
    with ctx.db.read() as s:
        extra = _form_context(s, ctx)
    return render(
        request,
        "habit_form.html",
        ctx,
        status=422,
        nav="habits",
        f=form,
        errors=errs,
        habit=None,
        effective_note=None,
        **extra,
    )


def _habit_detail(s, ctx: Ctx, habit_id: int):
    habit = svc.get_owned(s, ctx.user.id, habit_id)
    loaded = load_user(s, ctx.user.id, ctx.today, ctx.week_start)
    info: HabitInfo = loaded.habits[habit.id]
    occs = streaks.occurrences(loaded.facts, info.domain)
    stats = streaks.streak_stats(occs)
    fixed = any(v.schedule in ("daily", "weekdays") for v in info.versions)
    cons7 = streaks.rolling_consistency(loaded.facts, info.domain, 7) if fixed else None
    cons30 = streaks.rolling_consistency(loaded.facts, info.domain, 30) if fixed else None
    goal_ids = list(s.scalars(select(m.HabitGoal.goal_id).where(m.HabitGoal.habit_id == habit.id)))
    events = s.scalars(
        select(m.EntryEvent)
        .where(m.EntryEvent.habit_id == habit.id)
        .order_by(m.EntryEvent.id.desc())
        .limit(15)
    ).all()
    return habit, info, loaded, stats, cons7, cons30, goal_ids, events


@router.get("/habits/{habit_id}")
def habit_page(request: Request, habit_id: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        habit, info, loaded, stats, cons7, cons30, goal_ids, events = _habit_detail(
            s, ctx, habit_id
        )
        form = svc.form_from_version(info.latest(), habit, goal_ids)
        extra = _form_context(s, ctx)
        quotas = open_quotas(loaded.facts, info.domain)
        pauses = [
            p for p in pause_svc.list_active(s, ctx.user.id) if p.habit_id in (None, habit.id)
        ]
    return render(
        request,
        "habit_detail.html",
        ctx,
        nav="habits",
        habit=habit,
        info=info,
        f=form,
        errors=[],
        stats=stats,
        cons7=cons7,
        cons30=cons30,
        events=events,
        quotas=quotas,
        pauses=pauses,
        describe=describe_schedule,
        flex=FLEX_KIND,
        effective_note=None,
        **extra,
    )


@router.post("/habits/{habit_id}")
def update_habit(
    request: Request,
    habit_id: int,
    data: Annotated[HabitFormIn, Form()],
    ctx: Ctx = Depends(get_ctx),
):
    form, errs = data.to_form()
    errs = errs + (form.validate() if not errs else [])
    if not errs:
        try:
            with ctx.db.write() as s:
                habit = svc.get_owned(s, ctx.user.id, habit_id)
                _, eff = svc.edit_habit(s, ctx.user.id, habit, form, ctx.today, ctx.week_start)
            note = ""
            if eff > ctx.today:
                note = eff.isoformat()
            return RedirectResponse(f"/habits/{habit_id}?saved=1&eff={note}", status_code=303)
        except ServiceError as exc:
            errs = [exc.message]
    with ctx.db.read() as s:
        habit, info, loaded, stats, cons7, cons30, goal_ids, events = _habit_detail(
            s, ctx, habit_id
        )
        extra = _form_context(s, ctx)
        quotas = open_quotas(loaded.facts, info.domain)
        pauses = [
            p for p in pause_svc.list_active(s, ctx.user.id) if p.habit_id in (None, habit.id)
        ]
    return render(
        request,
        "habit_detail.html",
        ctx,
        status=422,
        nav="habits",
        habit=habit,
        info=info,
        f=form,
        errors=errs,
        stats=stats,
        cons7=cons7,
        cons30=cons30,
        events=events,
        quotas=quotas,
        pauses=pauses,
        describe=describe_schedule,
        flex=FLEX_KIND,
        effective_note=None,
        **extra,
    )


@router.post("/habits/{habit_id}/archive")
def archive_habit(habit_id: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.write() as s:
        svc.set_active(s, svc.get_owned(s, ctx.user.id, habit_id), False, ctx.today)
    return RedirectResponse("/habits", status_code=303)


@router.post("/habits/{habit_id}/restore")
def restore_habit(habit_id: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.write() as s:
        svc.set_active(s, svc.get_owned(s, ctx.user.id, habit_id), True, ctx.today)
    return RedirectResponse(f"/habits/{habit_id}", status_code=303)


# ---------------------------------------------------------------- pauses


def _parse_dates(start: str, end: str) -> tuple[date, date]:
    try:
        return date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise ServiceError("Podaj poprawne daty pauzy.") from exc


@router.get("/pauses")
def pauses_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        habits = [
            h
            for h in load_user(
                s, ctx.user.id, ctx.today, ctx.week_start, since=ctx.today
            ).habits.values()
            if not h.row.archived_at
        ]
        pauses = pause_svc.list_active(s, ctx.user.id)
        names = {h.id: h.latest().name for h in habits}
    return render(
        request,
        "pauses.html",
        ctx,
        nav="habits",
        habits=habits,
        pauses=pauses,
        names=names,
        today=ctx.today,
    )


@router.post("/pauses/preview")
def pause_preview(
    request: Request,
    start: Annotated[str, Form()],
    end: Annotated[str, Form()],
    habit_id: Annotated[str, Form()] = "",
    ctx: Ctx = Depends(get_ctx),
):
    s_, e_ = _parse_dates(start, end)
    hid = int(habit_id) if habit_id.isdigit() else None
    with ctx.db.read() as s:
        pv = pause_svc.preview(s, ctx.user.id, hid, s_, e_, ctx.today, ctx.week_start)
    return fragment(request, "partials/pause_preview.html", ctx, pv=pv)


@router.post("/pauses")
def create_pause(
    request: Request,
    start: Annotated[str, Form()],
    end: Annotated[str, Form()],
    habit_id: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
    retro: Annotated[str, Form()] = "",
    ctx: Ctx = Depends(get_ctx),
):
    s_, e_ = _parse_dates(start, end)
    hid = int(habit_id) if habit_id.isdigit() else None
    with ctx.db.write() as s:
        pause_svc.create(
            s, ctx.user.id, hid, s_, e_, reason, ctx.today, ctx.week_start, bool(retro)
        )
    return RedirectResponse("/pauses", status_code=303)


@router.post("/pauses/{pause_id}/delete")
def delete_pause(pause_id: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.write() as s:
        pause_svc.delete(s, ctx.user.id, pause_id, ctx.today)
    return RedirectResponse("/pauses", status_code=303)


__all__ = ["NotFound", "router"]
