"""Settings, the 'more' menu and in-app explanations."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.deps import Ctx, get_ctx
from app.services import accounts
from app.ui import ACCENTS, render

router = APIRouter()

COMMON_TIMEZONES = [
    "Europe/Warsaw",
    "Europe/London",
    "Europe/Berlin",
    "Europe/Kyiv",
    "UTC",
    "America/New_York",
    "America/Los_Angeles",
    "Asia/Tokyo",
    "Australia/Sydney",
]


@router.get("/more")
def more_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    return render(request, "more.html", ctx, nav="more")


@router.get("/settings")
def settings_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    return render(
        request,
        "settings.html",
        ctx,
        nav="settings",
        errors=[],
        zones=COMMON_TIMEZONES,
        saved=request.query_params.get("saved"),
    )


@router.post("/settings")
def save_settings(
    request: Request,
    display_name: Annotated[str, Form()],
    accent: Annotated[str, Form()],
    timezone: Annotated[str, Form()],
    theme: Annotated[str, Form()],
    week_start: Annotated[int, Form()] = 0,
    share_scores: Annotated[str, Form()] = "",
    ctx: Ctx = Depends(get_ctx),
):
    from app.services.errors import ServiceError

    try:
        with ctx.db.write() as s:
            accounts.update_preferences(
                s,
                ctx.user.id,
                display_name,
                accent,
                timezone,
                theme,
                week_start,
                bool(share_scores),
            )
    except ServiceError as exc:
        return render(
            request,
            "settings.html",
            ctx,
            status=422,
            nav="settings",
            errors=[exc.message],
            zones=COMMON_TIMEZONES,
            saved=None,
        )
    return RedirectResponse("/settings?saved=1", status_code=303)


__all__ = ["ACCENTS", "router"]
