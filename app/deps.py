"""Per-request context: authentication, CSRF and the signed-in person."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select

from app import models as m
from app.auth import AuthError, resolve_identity
from app.db import Database
from app.domain.dates import local_today
from app.logging_setup import log_event
from app.web_security import SAFE_METHODS

log = logging.getLogger("app.auth")


@dataclass(frozen=True)
class UserView:
    id: int
    email: str
    display_name: str
    initials: str
    accent: str
    timezone: str
    theme: str
    week_start: int
    share_scores: bool

    @classmethod
    def of(cls, u: m.User) -> UserView:
        return cls(
            u.id,
            u.email,
            u.display_name,
            u.initials,
            u.accent,
            u.timezone,
            u.theme,
            u.week_start,
            u.share_scores,
        )


@dataclass
class Ctx:
    request: Request
    user: UserView
    friend: UserView | None
    today: date
    session_id: str
    csrf_token: str

    @property
    def db(self) -> Database:
        return self.request.app.state.db

    @property
    def week_start(self) -> int:
        return self.user.week_start


class CsrfError(Exception):
    pass


def _authenticate(request: Request) -> tuple[UserView, UserView | None]:
    st = request.app.state
    settings = st.settings
    if settings.dev_auth_enabled and not settings.is_production:
        email = (request.cookies.get("bed_dev_email") or "").lower()
        allowed = settings.allowed_email_list
        email = email if email in allowed else (allowed[0] if allowed else "")
        with st.db.read() as s:
            user = s.scalar(select(m.User).where(m.User.email == email))
            if user is None:
                raise AuthError("not_provisioned", 403)
            other = s.scalar(select(m.User).where(m.User.id != user.id).order_by(m.User.id))
            return UserView.of(user), UserView.of(other) if other else None
    claims = st.verifier.verify(request.headers.get("cf-access-jwt-assertion"))
    with st.db.write() as s:  # a write transaction because first login binds (iss, sub)
        user = resolve_identity(s, claims, settings.allowed_email_list)
        other = s.scalar(select(m.User).where(m.User.id != user.id).order_by(m.User.id))
        return UserView.of(user), UserView.of(other) if other else None


async def get_ctx(request: Request) -> Ctx:
    """Authenticate, validate CSRF for mutations and build the request context."""
    st = request.app.state
    try:
        user, friend = await run_in_threadpool(_authenticate, request)
    except AuthError as exc:
        log_event("auth_failure", logging.WARNING, category=exc.category, reason=exc.category)
        raise
    sid = request.scope.get("bed.session_id", "")
    csrf = st.csrf
    if request.method not in SAFE_METHODS:
        if not csrf.origin_ok(request.headers):
            log_event("csrf_rejected", logging.WARNING, category="origin")
            raise CsrfError("origin")
        token = request.headers.get("x-csrf-token")
        if token is None and "application/x-www-form-urlencoded" in request.headers.get(
            "content-type", ""
        ):
            form = await request.form()
            token = form.get("csrf_token")  # type: ignore[assignment]
        if not csrf.verify(token if isinstance(token, str) else None, sid, user.id):
            log_event("csrf_rejected", logging.WARNING, category="token")
            raise CsrfError("token")
    ctx = Ctx(
        request=request,
        user=user,
        friend=friend,
        today=local_today(user.timezone),
        session_id=sid,
        csrf_token=csrf.token(sid, user.id),
    )
    request.state.ctx = ctx
    return ctx
