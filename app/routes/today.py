"""Today (home), entry saves, undo and the optional daily check-in."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse

from app import models as m
from app.deps import Ctx, get_ctx
from app.domain.dates import add_months
from app.domain.types import FULL, MINIMUM, MISSED
from app.routes.common import clamp_day, fragment, parse_optional_float, prev_next
from app.services import checkins
from app.services import entries as entry_svc
from app.services import habits as habit_svc
from app.services.errors import Conflict, ServiceError
from app.services.loader import load_user
from app.services.today import build_row, build_today, entry_meta, friend_today, last_slips
from app.ui import render

router = APIRouter()


def _since(day: date, today: date) -> date:
    first_of_prev_month = add_months(today.replace(day=1), -1)
    return min(first_of_prev_month, day - timedelta(days=45), today - timedelta(days=45))


def _view(s, ctx: Ctx, day: date):
    since = _since(day, ctx.today)
    loaded = load_user(s, ctx.user.id, ctx.today, ctx.week_start, since=since)
    meta = entry_meta(s, ctx.user.id, day - timedelta(days=1), day)
    slips = last_slips(s, ctx.user.id, day)
    return loaded, build_today(loaded, day, meta, slips), (meta, slips)


@router.get("/")
def today_page(request: Request, d: date | None = Query(None), ctx: Ctx = Depends(get_ctx)):
    if d is not None and d > ctx.today:
        return RedirectResponse("/", status_code=303)
    day = clamp_day(d, ctx.today)
    friend = None
    with ctx.db.read() as s:
        loaded, view, _ = _view(s, ctx, day)
        has_habits = bool(loaded.habits)
        if ctx.friend and ctx.friend.share_scores and day == ctx.today:
            fl = load_user(
                s,
                ctx.friend.id,
                ctx.today,
                ctx.friend.week_start,
                since=ctx.today - timedelta(days=2),
            )
            friend = friend_today(fl, ctx.friend.display_name, day)
        checkin = checkins.get(s, ctx.user.id, day)
        checkin_data = (
            (checkin.energy, checkin.mood, checkin.reflection) if checkin else (None, None, "")
        )
    prev_day, next_day = prev_next(day, ctx.today)
    return render(
        request,
        "today.html",
        ctx,
        nav="today",
        view=view,
        day=day,
        prev_day=prev_day,
        next_day=next_day,
        friend=friend,
        has_habits=has_habits,
        checkin=checkin_data,
        saved_msg=None,
    )


def _row_response(
    request, ctx, s, habit_id: int, day: date, message=None, status=200, saved=False, headers=None
):
    loaded, view, (meta, slips) = _view(s, ctx, day)
    info = loaded.habits.get(habit_id)
    row = (
        build_row(info, loaded.facts, day, meta.get(habit_id, {}), slips.get(habit_id))
        if info
        else None
    )
    if row is None:  # habit no longer applies on that day (e.g. just archived)
        return fragment(request, "partials/empty.html", ctx, status=status, headers=headers)
    return fragment(
        request,
        "partials/habit_row_oob.html",
        ctx,
        status=status,
        headers=headers,
        r=row,
        day=day,
        view=view,
        message=message,
        saved=saved,
    )


def _derive_state(version: m.HabitVersion, value: float | None) -> str | None:
    if value is None:
        return None
    if version.full_threshold is not None and value >= version.full_threshold:
        return FULL
    if version.min_threshold is not None and value >= version.min_threshold:
        return MINIMUM
    if version.min_threshold is not None or version.full_threshold is not None:
        return MISSED
    return None


@router.post("/entries/{habit_id}")
def save_entry(
    request: Request,
    habit_id: int,
    day: Annotated[date, Form(alias="date")],
    state: Annotated[str, Form()] = "full",
    rev: Annotated[int | None, Form()] = None,
    value: Annotated[str | None, Form()] = None,
    note: Annotated[str | None, Form()] = None,
    ctx: Ctx = Depends(get_ctx),
):
    num = parse_optional_float(value)
    if value and value.strip() and num is None:
        raise ServiceError("Wartość musi być liczbą.")
    try:
        with ctx.db.write() as s:  # short transaction: commit before any rendering
            if state == "auto":
                version = habit_svc.version_in_force(s, habit_id, day)
                derived = _derive_state(version, num) if version else None
                if derived is None:
                    raise ServiceError("Podaj wartość albo wybierz status.")
                state = derived
            res = entry_svc.set_entry(
                s,
                ctx.user.id,
                habit_id,
                day,
                state,
                ctx.today,
                expected_revision=rev,
                value=num,
                note=note,
            )
        message, status, headers = ("Zapisano." if res.changed else "Już zapisane."), 200, None
    except Conflict as exc:
        message, status, headers = exc.message, 409, {"X-Bed-Message": _q(exc.message)}
    with ctx.db.read() as s:
        return _row_response(
            request,
            ctx,
            s,
            habit_id,
            day,
            message,
            status=status,
            saved=status == 200,
            headers=headers,
        )


@router.post("/entries/{habit_id}/undo")
def undo_entry(
    request: Request,
    habit_id: int,
    day: Annotated[date, Form(alias="date")],
    rev: Annotated[int | None, Form()] = None,
    ctx: Ctx = Depends(get_ctx),
):
    try:
        with ctx.db.write() as s:
            res = entry_svc.undo_entry(s, ctx.user.id, habit_id, day, rev)
        message, status, headers = ("Cofnięto." if res.changed else "Już cofnięte."), 200, None
    except Conflict as exc:
        message, status, headers = exc.message, 409, {"X-Bed-Message": _q(exc.message)}
    with ctx.db.read() as s:
        return _row_response(
            request,
            ctx,
            s,
            habit_id,
            day,
            message,
            status=status,
            saved=status == 200,
            headers=headers,
        )


def _q(message: str) -> str:
    from urllib.parse import quote

    return quote(message, safe=" .,:;!?-()")


@router.post("/checkin")
def save_checkin(
    request: Request,
    day: Annotated[date, Form(alias="date")],
    energy: Annotated[str, Form()] = "",
    mood: Annotated[str, Form()] = "",
    reflection: Annotated[str, Form()] = "",
    ctx: Ctx = Depends(get_ctx),
):
    def num(x: str) -> int | None:
        return int(x) if x.strip().isdigit() else None

    with ctx.db.write() as s:
        c = checkins.save(s, ctx.user.id, day, ctx.today, num(energy), num(mood), reflection)
        data = (c.energy, c.mood, c.reflection)
    return fragment(request, "partials/checkin.html", ctx, day=day, checkin=data, saved=True)
