"""Seasons: 12-week planning cycles with independent plans and a closing summary."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app import models as m
from app.deps import Ctx, get_ctx
from app.services import seasons as svc
from app.services.errors import ServiceError
from app.ui import render

router = APIRouter()


@router.get("/seasons")
def seasons_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        seasons = list(
            s.scalars(
                select(m.Season)
                .join(m.SeasonParticipant)
                .where(m.SeasonParticipant.user_id == ctx.user.id)
                .order_by(m.Season.start_date.desc())
            )
        )
        current = svc.current_season(s, ctx.today)
        has_active = any(x.status != "completed" for x in seasons)
        last_end = max((x.end_date for x in seasons), default=None)
    suggested = (last_end + timedelta(days=1)) if last_end and last_end >= ctx.today else ctx.today
    from app.domain.dates import week_start_of

    suggested = week_start_of(suggested, ctx.week_start) if suggested == ctx.today else suggested
    return render(
        request,
        "seasons.html",
        ctx,
        nav="seasons",
        seasons=seasons,
        current=current,
        has_active=has_active,
        suggested=suggested,
        defaults=svc.DEFAULT_SETTINGS,
    )


@router.post("/seasons")
def create_season(
    name: Annotated[str, Form()],
    start: Annotated[str, Form()],
    weeks: Annotated[int, Form()] = 12,
    min_credit_pct: Annotated[int, Form()] = 50,
    target_pct: Annotated[int, Form()] = 85,
    ctx: Ctx = Depends(get_ctx),
):
    try:
        start_d = date.fromisoformat(start)
    except ValueError as exc:
        raise ServiceError("Podaj poprawną datę startu.") from exc
    with ctx.db.write() as s:
        ids = [u for (u,) in s.execute(select(m.User.id).order_by(m.User.id))]
        sea = svc.create_season(s, name, start_d, weeks, ids, min_credit_pct, target_pct)
        sid = sea.id
    return RedirectResponse(f"/seasons/{sid}", status_code=303)


@router.get("/seasons/{season_id}")
def season_page(request: Request, season_id: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        sea = svc.get_member(s, ctx.user.id, season_id)
        stats = svc.season_stats(s, sea, ctx.today, ctx.user.id)
        names = {u.id: u.display_name for u in s.scalars(select(m.User))}
        goals = list(
            s.scalars(
                select(m.Goal).where(
                    m.Goal.season_id == sea.id,
                    (m.Goal.user_id == ctx.user.id) | (m.Goal.visibility == "shared"),
                )
            )
        )
        challenges = list(s.scalars(select(m.Challenge).where(m.Challenge.season_id == sea.id)))
    weeks = sea.settings.get("weeks", 12)
    cur_week = (
        max(1, min((ctx.today - sea.start_date).days // 7 + 1, weeks))
        if ctx.today >= sea.start_date
        else 0
    )
    phases = []
    for i in range(1, weeks + 1):
        name, text = svc.season_phase(i, weeks)
        if not phases or phases[-1][0] != name:
            phases.append([name, text, i, i])
        else:
            phases[-1][3] = i
    saved = (sea.final_stats or {}).get("people", {})
    return render(
        request,
        "season.html",
        ctx,
        nav="seasons",
        sea=sea,
        stats=stats,
        names=names,
        goals=goals,
        challenges=challenges,
        cur_week=cur_week,
        weeks=weeks,
        phases=phases,
        saved=saved,
        can_complete=sea.status != "completed",
    )


@router.post("/seasons/{season_id}/complete")
def complete_season(
    season_id: int, summary: Annotated[str, Form()] = "", ctx: Ctx = Depends(get_ctx)
):
    with ctx.db.write() as s:
        svc.complete_season(s, ctx.user.id, season_id, summary, ctx.today)
    return RedirectResponse(f"/seasons/{season_id}", status_code=303)
