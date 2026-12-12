from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app import models as m
from app.deps import Ctx, get_ctx
from app.domain import challenges as dom
from app.routes.common import parse_optional_float
from app.services import challenges as svc
from app.services.errors import ServiceError
from app.ui import render

router = APIRouter()
OUTCOME_LABELS = {
    "won": "Wygrane",
    "not_won": "Niewygrane",
    "awaiting_data": "Czeka na komplet danych",
    "in_progress": "W toku",
}


def _mine(s, ctx: Ctx):
    ids = [
        c
        for (c,) in s.execute(
            select(m.ChallengeParticipant.challenge_id).where(
                m.ChallengeParticipant.user_id == ctx.user.id
            )
        )
    ]
    return list(
        s.scalars(
            select(m.Challenge)
            .where(m.Challenge.id.in_(ids or [-1]))
            .order_by(m.Challenge.start_date.desc())
        )
    )


@router.get("/challenges")
def challenges_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        items = []
        for ch in _mine(s, ctx):
            res = (
                svc.evaluate_challenge(s, ch, ctx.today)
                if ch.status in ("active", "completed")
                else None
            )
            people = {p.user_id: p.role for p in svc.participants(s, ch.id)}
            items.append(
                {
                    "ch": ch,
                    "res": res,
                    "incoming": ch.status == "proposed" and people.get(ctx.user.id) == "invitee",
                    "desc": dom.describe(ch.rule),
                }
            )
    return render(
        request, "challenges.html", ctx, nav="challenges", items=items, labels=OUTCOME_LABELS
    )


@router.get("/challenges/new")
def new_challenge(request: Request, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        commons = list(s.scalars(select(m.CommonHabit).order_by(m.CommonHabit.name)))
    return render(
        request,
        "challenge_form.html",
        ctx,
        nav="challenges",
        kinds=dom.KINDS,
        commons=commons,
        errors=[],
        f={},
        start=ctx.today,
        end=ctx.today + timedelta(days=27),
    )


@router.post("/challenges")
def create_challenge(
    request: Request,
    title: Annotated[str, Form()],
    kind: Annotated[str, Form()],
    start: Annotated[str, Form()],
    end: Annotated[str, Form()],
    threshold: Annotated[str, Form()] = "",
    days: Annotated[str, Form()] = "",
    weeks: Annotated[str, Form()] = "",
    pp: Annotated[str, Form()] = "",
    common_habit_id: Annotated[str, Form()] = "",
    reward: Annotated[str, Form()] = "",
    ctx: Ctx = Depends(get_ctx),
):
    if ctx.friend is None:
        raise ServiceError("Wyzwanie wymaga drugiej osoby w aplikacji.")
    try:
        s_, e_ = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise ServiceError("Podaj poprawne daty.") from exc
    rule: dict = {"kind": kind}
    if threshold.strip():
        rule["threshold"] = parse_optional_float(threshold)
    if pp.strip():
        rule["pp"] = parse_optional_float(pp)
    if days.strip().isdigit():
        rule["days"] = int(days)
    if weeks.strip().isdigit():
        rule["weeks"] = int(weeks)
    if common_habit_id.strip().isdigit():
        rule["common_habit_id"] = int(common_habit_id)
    with ctx.db.write() as s:
        ch = svc.propose(s, ctx.user.id, ctx.friend.id, title, rule, s_, e_, reward, ctx.today)
        cid = ch.id
    return RedirectResponse(f"/challenges#c{cid}", status_code=303)


@router.post("/challenges/{cid}/accept")
def accept_challenge(cid: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.write() as s:
        svc.accept(s, ctx.user.id, cid, ctx.today)
    return RedirectResponse("/challenges", status_code=303)


@router.post("/challenges/{cid}/decline")
def decline_challenge(cid: int, ctx: Ctx = Depends(get_ctx)):
    with ctx.db.write() as s:
        svc.decline(s, ctx.user.id, cid)
    return RedirectResponse("/challenges", status_code=303)
