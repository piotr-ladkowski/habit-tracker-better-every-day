"""Development-only identity picker. Registered only when DEV_AUTH_ENABLED and not production."""

from __future__ import annotations

from html import escape
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.exceptions import HTTPException

router = APIRouter()

COOKIE = "bed_dev_email"


@router.get("/dev/login", response_class=HTMLResponse, include_in_schema=False)
def dev_login(request: Request) -> HTMLResponse:
    emails = request.app.state.settings.allowed_email_list
    current = (request.cookies.get(COOKIE) or (emails[0] if emails else "")).lower()
    forms = "".join(
        f'<form method="post" action="/dev/login"><input type="hidden" name="email" value="{escape(e)}">'
        f'<button type="submit">{escape(e)}{" (current)" if e == current else ""}</button></form>'
        for e in emails
    )
    page = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Development login</title>'
        '<link rel="stylesheet" href="/static/app.css"></head><body><main class="wide">'
        "<h1>Development login</h1><p>This page exists only because DEV_AUTH_ENABLED is on and "
        "APP_ENV is not production. Pick who you are acting as.</p>"
        + forms
        + "</main></body></html>"
    )
    return HTMLResponse(page)


@router.post("/dev/login", include_in_schema=False)
def dev_login_post(request: Request, email: Annotated[str, Form()]) -> RedirectResponse:
    st = request.app.state
    if not st.csrf.origin_ok(request.headers):
        raise HTTPException(403)
    email = email.strip().lower()
    if email not in st.settings.allowed_email_list:
        raise HTTPException(400)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, email, httponly=True, samesite="lax", path="/")
    return resp
