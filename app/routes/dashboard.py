"""Dashboard (How am I doing? How is my friend? Are we improving? What next?)."""

from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, Depends, Query, Request

from app.deps import Ctx, get_ctx
from app.routes.common import fragment
from app.services import dashboard as svc
from app.services import reports
from app.services.achievements import CATALOG_NAMES  # noqa: F401  (re-exported for templates)
from app.services.errors import ServiceError
from app.ui import render

router = APIRouter()


def _custom(frm: str | None, to: str | None) -> tuple[date, date] | None:
    if not frm or not to:
        return None
    try:
        return date.fromisoformat(frm), date.fromisoformat(to)
    except ValueError as exc:
        raise ServiceError("Podaj poprawne daty zakresu.") from exc


def _chart_json(d: svc.Dashboard, ctx: Ctx) -> str:
    labels = [r[0] for r in d.series]
    sets = [{"label": ctx.user.display_name, "data": [r[1] for r in d.series]}]
    colors = ["--accent"]
    if any(r[2] is not None for r in d.series) and ctx.friend:
        sets.append({"label": ctx.friend.display_name, "data": [r[2] for r in d.series]})
        sets.append({"label": "Team Score", "data": [r[3] for r in d.series], "dashed": True})
        colors += ["--muted", "--text"]
    return json.dumps({"labels": labels, "datasets": sets, "colors": colors, "max": 100})


def _page(request: Request, ctx: Ctx, w: str, frm: str | None, to: str | None, fragment_only: bool):
    d = svc.build(ctx.db, ctx, w, _custom(frm, to))
    tpl = "partials/dashboard_body.html" if fragment_only else "dashboard.html"
    kw = dict(
        nav="dashboard",
        d=d,
        chart=_chart_json(d, ctx),
        keys=reports.WINDOW_KEYS,
        labels=reports.WINDOW_LABELS,
        w=d.window.key,
        frm=frm or "",
        to=to or "",
    )
    if fragment_only:
        return fragment(request, tpl, ctx, **kw)
    return render(request, tpl, ctx, **kw)


@router.get("/dashboard")
def dashboard(
    request: Request,
    w: str = Query("week"),
    frm: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    ctx: Ctx = Depends(get_ctx),
):
    return _page(request, ctx, w, frm, to, False)


@router.get("/dashboard/body")
def dashboard_body(
    request: Request,
    w: str = Query("week"),
    frm: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    ctx: Ctx = Depends(get_ctx),
):
    return _page(request, ctx, w, frm, to, True)
