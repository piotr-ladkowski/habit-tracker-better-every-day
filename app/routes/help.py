from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.deps import Ctx, get_ctx
from app.ui import render

router = APIRouter()


@router.get("/help")
def help_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    return render(request, "help.html", ctx, nav="help")


@router.get("/guide")
def guide_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    return render(request, "guide.html", ctx, nav="guide")
