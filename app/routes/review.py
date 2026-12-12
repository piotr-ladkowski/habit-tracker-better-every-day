"""Weekly review: 5-15 minutes, optional prompts, explicit closing of open evidence."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app import models as m
from app.deps import Ctx, get_ctx
from app.domain.dates import period_containing
from app.routes.common import fragment
from app.services import achievements as ach_svc
from app.services import entries as entry_svc
from app.services import reports, reviews
from app.services.errors import ServiceError
from app.services.loader import load_user
from app.ui import render

router = APIRouter()


def _default_week(ctx: Ctx) -> date:
    cur = period_containing("week", ctx.today, ctx.week_start)
    return cur.start - timedelta(days=7) if (ctx.today - cur.start).days <= 1 else cur.start


def _week(raw: date | None, ctx: Ctx) -> date:
    d = raw or _default_week(ctx)
    return period_containing("week", min(d, ctx.today), ctx.week_start).start


def _unresolved(s, ctx: Ctx, ws: date):
    loaded = load_user(s, ctx.user.id, ctx.today, ctx.week_start)
    we = ws + timedelta(days=6)
    return loaded, reviews.unresolved_for(loaded, ws, we)


@router.get("/review")
def review_page(request: Request, week: date | None = Query(None), ctx: Ctx = Depends(get_ctx)):
    ws = _week(week, ctx)
    we = ws + timedelta(days=6)
    ach_svc.reconcile_if_dirty(ctx.db, ctx.today)
    win = reports.Window("custom", ws, we, "week")
    with ctx.db.read() as s:
        loaded, unresolved = _unresolved(s, ctx, ws)
        me = reports.person_result(loaded.facts, win, ctx.week_start)
        friend = None
        shared_review = None
        if ctx.friend:
            if ctx.friend.share_scores:
                fl = load_user(s, ctx.friend.id, ctx.today, ctx.friend.week_start)
                friend = reports.person_result(fl.facts, win, ctx.friend.week_start)
            shared_review = s.scalar(
                select(m.Review).where(
                    m.Review.user_id == ctx.friend.id,
                    m.Review.week_start == ws,
                    m.Review.shared.is_(True),
                    m.Review.status == "done",
                )
            )
        rated = [
            (loaded.habits[h].current(ctx.today).name, st.habit_rate)
            for h, st in me.score.habits.items()
            if st.target >= 2 and st.habit_rate is not None
        ]
        rated.sort(key=lambda x: -x[1])
        strongest, struggling = rated[:2], [r for r in rated[::-1][:2] if r[1] < 0.8]
        awards = [a for a in ach_svc.list_awards(s, ctx.user.id, 50) if ws <= a.unlocked_on <= we]
        goal_updates = list(
            s.execute(
                select(
                    m.Goal.title, m.GoalUpdate.local_date, m.GoalUpdate.value, m.GoalUpdate.event
                )
                .join(m.GoalUpdate, m.GoalUpdate.goal_id == m.Goal.id)
                .where(
                    m.Goal.user_id == ctx.user.id,
                    m.GoalUpdate.local_date >= ws,
                    m.GoalUpdate.local_date <= we,
                    m.GoalUpdate.event != "created",
                )
                .order_by(m.GoalUpdate.local_date)
            )
        )
        challenges = list(
            s.scalars(
                select(m.Challenge)
                .join(m.ChallengeParticipant, m.ChallengeParticipant.challenge_id == m.Challenge.id)
                .where(
                    m.ChallengeParticipant.user_id == ctx.user.id,
                    m.Challenge.status == "active",
                    m.Challenge.start_date <= we,
                    m.Challenge.end_date >= ws,
                )
            )
        )
        review = reviews.get_review(s, ctx.user.id, ws)
        history = list(
            s.scalars(
                select(m.Review)
                .where(m.Review.user_id == ctx.user.id, m.Review.status == "done")
                .order_by(m.Review.week_start.desc())
                .limit(8)
            )
        )
        due = reviews.due_assessments(s, loaded, ctx.today)
    return render(
        request,
        "review.html",
        ctx,
        nav="review",
        ws=ws,
        we=we,
        me=me,
        friend=friend,
        unresolved=unresolved,
        strongest=strongest,
        struggling=struggling,
        awards=awards,
        goal_updates=goal_updates,
        challenges=challenges,
        review=review,
        history=history,
        prompts=reviews.PROMPTS,
        due=due,
        shared_review=shared_review,
        prev_week=ws - timedelta(days=7),
        next_week=ws + timedelta(days=7) if ws + timedelta(days=7) <= ctx.today else None,
    )


def _unresolved_fragment(request, ctx: Ctx, ws: date, message: str | None = None):
    with ctx.db.read() as s:
        _, un = _unresolved(s, ctx, ws)
    return fragment(
        request, "partials/review_unresolved.html", ctx, unresolved=un, ws=ws, message=message
    )


@router.post("/review/resolve")
def resolve_day(
    request: Request,
    habit_id: Annotated[int, Form()],
    day: Annotated[date, Form(alias="date")],
    week: Annotated[date, Form()],
    ctx: Ctx = Depends(get_ctx),
):
    with ctx.db.write() as s:
        reviews.resolve_days_as_missed(s, ctx.user.id, [(habit_id, day)], ctx.today)
    return _unresolved_fragment(request, ctx, _week(week, ctx), "Zapisano jako pominięte.")


@router.post("/review/resolve-all")
def resolve_all(request: Request, week: Annotated[date, Form()], ctx: Ctx = Depends(get_ctx)):
    ws = _week(week, ctx)
    with ctx.db.write() as s:
        _, un = _unresolved(s, ctx, ws)
        n = reviews.resolve_days_as_missed(
            s, ctx.user.id, [(x.habit_id, x.day) for x in un.days], ctx.today
        )
    return _unresolved_fragment(request, ctx, ws, f"Zapisano {n} jako pominięte.")


@router.post("/review/confirm")
def confirm_quota(
    request: Request,
    habit_id: Annotated[int, Form()],
    period_start: Annotated[date, Form()],
    week: Annotated[date, Form()],
    ctx: Ctx = Depends(get_ctx),
):
    with ctx.db.write() as s:
        entry_svc.confirm_period(s, ctx.user.id, habit_id, period_start, ctx.today, ctx.week_start)
    return _unresolved_fragment(
        request, ctx, _week(week, ctx), "Potwierdzono: nic więcej w tym okresie."
    )


@router.post("/review/assess")
def assess(
    habit_id: Annotated[int, Form()],
    remembers: Annotated[int, Form()],
    natural: Annotated[int, Form()],
    effort: Annotated[int, Form()],
    week: Annotated[date, Form()],
    ctx: Ctx = Depends(get_ctx),
):
    with ctx.db.write() as s:
        reviews.save_assessment(s, ctx.user.id, habit_id, ctx.today, remembers, natural, effort)
    return RedirectResponse(f"/review?week={week.isoformat()}", status_code=303)


@router.post("/review/save")
async def save_review(request: Request, ctx: Ctx = Depends(get_ctx)):
    form = await request.form()
    try:
        ws = _week(date.fromisoformat(str(form.get("week"))), ctx)
    except ValueError as exc:
        raise ServiceError("Nieprawidłowy tydzień.") from exc
    answers = {k: str(v) for k, v in form.items() if k in reviews.PROMPT_KEYS}
    complete = form.get("action") == "complete"
    shared = bool(form.get("shared"))

    def work() -> None:
        with ctx.db.write() as s:
            reviews.save_review(s, ctx.user.id, ws, answers, shared, complete)

    await run_in_threadpool(work)
    return RedirectResponse(
        f"/review?week={ws.isoformat()}&saved={'done' if complete else 'draft'}", status_code=303
    )
