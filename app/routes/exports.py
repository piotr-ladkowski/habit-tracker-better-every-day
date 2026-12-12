"""Owner-scoped exports. Never exposes the database or the other person's private content."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Response

from app.deps import Ctx, get_ctx
from app.services import exports

router = APIRouter()


@router.get("/export/habits.csv")
def export_csv(ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        body = exports.habits_csv(s, ctx.user.id)
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="better-every-day-habits.csv"'},
    )


@router.get("/export/data.json")
def export_json(ctx: Ctx = Depends(get_ctx)):
    with ctx.db.read() as s:
        data = exports.personal_json(s, ctx.user.id)
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="better-every-day-data.json"'},
    )
