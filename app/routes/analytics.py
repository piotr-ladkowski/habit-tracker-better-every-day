"""Analytics: trends, per-habit rates, rhythm and (private) check-in associations.

Sections load lazily as HTMX fragments so the page stays fast with years of history.
"""

from __future__ import annotations

import json
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from app import models as m
from app.deps import Ctx, get_ctx
from app.domain import streaks
from app.routes.common import fragment
from app.services import insights, reports
from app.services.loader import load_user
from app.ui import WEEKDAYS, render

router = APIRouter()
WEEKS_CHOICES = (12, 26, 52)


@router.get("/analytics")
def analytics_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    return render(request, "analytics.html", ctx, nav="analytics", weeks_choices=WEEKS_CHOICES)


@router.get("/analytics/section/trend")
def section_trend(request: Request, weeks: int = Query(26), ctx: Ctx = Depends(get_ctx)):
    weeks = weeks if weeks in WEEKS_CHOICES else 26
    with ctx.db.read() as s:
        loaded = load_user(
            s, ctx.user.id, ctx.today, ctx.week_start, since=ctx.today - timedelta(weeks=weeks + 8)
        )
        series = reports.weekly_series(loaded.facts, weeks, ctx.week_start)
        months = reports.monthly_series(loaded.facts, 12)
        friend_series = None
        if ctx.friend and ctx.friend.share_scores:
            fl = load_user(
                s,
                ctx.friend.id,
                ctx.today,
                ctx.friend.week_start,
                since=ctx.today - timedelta(weeks=weeks + 8),
            )
            friend_series = reports.weekly_series(fl.facts, weeks, ctx.friend.week_start)
    habit = [p.score.habit_score for p in series]
    cons = [p.score.consistency_score for p in series]
    avg = reports.rolling_average(habit, 4)
    datasets = [
        {"label": "Habit Score", "data": habit},
        {"label": "Consistency Score", "data": cons},
        {"label": "Habit Score, średnia 4 tyg.", "data": avg, "dashed": True},
    ]
    colors = ["--accent", "--muted", "--text"]
    if friend_series:
        datasets.append(
            {
                "label": f"Habit Score: {ctx.friend.display_name}",
                "data": [p.score.habit_score for p in friend_series],
                "dashed": True,
            }
        )
        colors.append("--bad")
    chart = json.dumps(
        {"labels": [p.label for p in series], "datasets": datasets, "colors": colors, "max": 100}
    )
    finals = sorted(
        [p for p in series if p.score.is_final and p.score.habit_score is not None],
        key=lambda p: -p.score.habit_score,
    )[:3]
    return fragment(
        request,
        "partials/analytics_trend.html",
        ctx,
        series=series,
        chart=chart,
        best=finals,
        months=months,
        weeks=weeks,
        weeks_choices=WEEKS_CHOICES,
    )


@router.get("/analytics/section/habits")
def section_habits(request: Request, w: str = Query("30d"), ctx: Ctx = Depends(get_ctx)):
    key = w if w in ("week", "prev_week", "month", "30d") else "30d"
    win = reports.resolve_window(key, ctx.today, ctx.week_start)
    with ctx.db.read() as s:
        loaded = load_user(s, ctx.user.id, ctx.today, ctx.week_start)
        res = reports.person_result(loaded.facts, win, ctx.week_start)
        rows = []
        for hid, st in res.score.habits.items():
            info = loaded.habits[hid]
            v = info.current(ctx.today)
            sk = streaks.streak_stats(streaks.occurrences(loaded.facts, info.domain))
            rows.append({"name": v.name, "weight": v.weight, "st": st, "streak": sk})
        rows.sort(key=lambda r: (-r["weight"], r["name"].lower()))
    return fragment(
        request, "partials/analytics_habits.html", ctx, rows=rows, win=win, key=key, res=res
    )


@router.get("/analytics/section/rhythm")
def section_rhythm(request: Request, ctx: Ctx = Depends(get_ctx)):
    start = ctx.today - timedelta(days=90)
    with ctx.db.read() as s:
        loaded = load_user(
            s, ctx.user.id, ctx.today, ctx.week_start, since=start - timedelta(days=40)
        )
        rows = insights.weekday_profile(loaded, start, ctx.today)
        series = reports.weekly_series(loaded.facts, 12, ctx.week_start)
    return fragment(
        request,
        "partials/analytics_rhythm.html",
        ctx,
        rows=rows,
        series=series,
        weekdays=WEEKDAYS,
        start=start,
    )


@router.get("/analytics/section/checkins")
def section_checkins(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        loaded = load_user(s, ctx.user.id, ctx.today, ctx.week_start)
        rows = s.execute(
            select(m.CheckIn.local_date, m.CheckIn.energy, m.CheckIn.mood).where(
                m.CheckIn.user_id == ctx.user.id
            )
        )
        data = {d: (e, mo) for d, e, mo in rows}
        assoc = insights.checkin_associations(loaded, data)
    return fragment(
        request,
        "partials/analytics_checkins.html",
        ctx,
        assoc=assoc,
        n=len(data),
        min_pairs=insights.MIN_PAIRED_DAYS,
        min_group=insights.MIN_GROUP_DAYS,
    )
