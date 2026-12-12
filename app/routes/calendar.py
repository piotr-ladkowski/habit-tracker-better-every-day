"""Calendar: month grid, week table, single-habit history and common-habit comparison."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from app import models as m
from app.deps import Ctx, get_ctx
from app.domain.dates import add_months, daterange, week_start_of
from app.services import calendar as cal
from app.services.errors import NotFound, ServiceError
from app.services.loader import load_user
from app.ui import MONTHS_NOM, render

router = APIRouter()


def _parse_month(raw: str | None, today: date) -> date:
    if not raw:
        return today.replace(day=1)
    try:
        y, mo = raw.split("-")
        return date(int(y), int(mo), 1)
    except (ValueError, TypeError) as exc:
        raise ServiceError("Nieprawidłowy miesiąc.") from exc


@router.get("/calendar")
def calendar_page(
    request: Request,
    month: str | None = Query(None),
    habit: int | None = Query(None),
    common: int | None = Query(None),
    view: str = Query("month"),
    week: date | None = Query(None),
    ctx: Ctx = Depends(get_ctx),
):
    first = _parse_month(month, ctx.today)
    if first > ctx.today.replace(day=1):
        first = ctx.today.replace(day=1)
    with ctx.db.read() as s:
        loaded = load_user(s, ctx.user.id, ctx.today, ctx.week_start)
        habits = sorted(loaded.habits.values(), key=lambda i: i.latest().name.lower())
        commons = [
            (c.id, c.name)
            for c in s.scalars(select(m.CommonHabit).order_by(m.CommonHabit.name))
            if any(h.row.common_habit_id == c.id for h in habits)
        ]
        ctxv: dict = dict(
            nav="calendar",
            habits=habits,
            commons=commons,
            view=view,
            habit_id=habit,
            common_id=common,
            first=first,
            prev_month=add_months(first, -1),
            next_month=add_months(first, 1) if add_months(first, 1) <= ctx.today else None,
            month_name=f"{MONTHS_NOM[first.month - 1]} {first.year}",
            SYMBOL=cal.SYMBOL,
        )
        if common is not None:
            mine = next((h for h in habits if h.row.common_habit_id == common), None)
            if mine is None:
                raise NotFound("Nie znaleziono wspólnego nawyku.")
            theirs = None
            if ctx.friend:
                fl = load_user(s, ctx.friend.id, ctx.today, ctx.friend.week_start)
                theirs = next(
                    (
                        h
                        for h in fl.habits.values()
                        if h.row.common_habit_id == common
                        and h.latest().visibility == "shared"
                        and not h.row.archived_at
                    ),
                    None,
                )
            end = add_months(first, 1) - timedelta(days=1)
            rows = []
            for d in daterange(first, min(end, ctx.today)):
                rows.append(
                    (
                        d,
                        cal.habit_cell(loaded.facts, mine, d),
                        cal.habit_cell(fl.facts, theirs, d) if theirs else None,
                    )
                )
            ctxv.update(rows=rows, mine=mine, theirs_present=theirs is not None, mode="common")
        elif habit is not None:
            info = loaded.habits.get(habit)
            if info is None:
                raise NotFound("Nie znaleziono nawyku.")
            start, end = cal.month_grid(first, ctx.week_start)
            cells = [
                cal.Cell(d, cal.habit_cell(loaded.facts, info, d), d.month == first.month)
                for d in daterange(start, end)
            ]
            ctxv.update(cells=cells, info=info, mode="habit")
        elif view == "week":
            ws = week_start_of(week or ctx.today, ctx.week_start)
            days = list(daterange(ws, ws + timedelta(days=6)))
            table = [
                (info, [cal.habit_cell(loaded.facts, info, d) for d in days])
                for info in habits
                if info.at(ws + timedelta(days=6)) or info.at(ws)
            ]
            ctxv.update(
                days=days,
                table=table,
                ws=ws,
                prev_week=ws - timedelta(days=7),
                next_week=ws + timedelta(days=7) if ws + timedelta(days=7) <= ctx.today else None,
                mode="week",
            )
        else:
            start, end = cal.month_grid(first, ctx.week_start)
            totals = cal.day_totals(loaded, start, end, first.month)
            ctxv.update(totals=list(totals.values()), mode="month")
    ctxv["dow"] = [(i + ctx.week_start) % 7 for i in range(7)]
    return render(request, "calendar.html", ctx, **ctxv)
