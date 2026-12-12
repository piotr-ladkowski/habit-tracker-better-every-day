"""ASGI middleware and helpers: host allowlist, body limit, headers, CSRF, request context."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time
import uuid
from urllib.parse import urlsplit

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings
from app.logging_setup import request_id_var

PROBE_PATHS = frozenset({"/healthz", "/readyz", "/metrics"})
RID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
log = logging.getLogger("app.http")

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; object-src 'none'; manifest-src 'self'"
)
STATIC_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": CSP,
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class HostGuard:
    """Reject unexpected Host headers. Probes and scrapes (often addressed by pod IP) are
    exempt from the host check only; application routes keep the strict allowlist."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.hosts = settings.allowed_hosts()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and scope.get("path") not in PROBE_PATHS:
            host = Headers(scope=scope).get("host", "")
            name = host.rsplit(":", 1)[0].lower() if not host.startswith("[") else host.lower()
            if name not in self.hosts:
                resp = PlainTextResponse("Bad request", status_code=400)
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


class BodyLimit:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length")
        if declared and declared.isdigit() and int(declared) > self.max:
            await PlainTextResponse("Payload too large", status_code=413)(scope, receive, send)
            return
        seen = 0
        too_big = False

        async def limited() -> Message:
            nonlocal seen, too_big
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > self.max:
                    too_big = True
                    return {"type": "http.request", "body": b"", "more_body": False}
            return msg

        started = False

        async def guarded_send(msg: Message) -> None:
            nonlocal started
            started = True
            await send(msg)

        await self.app(scope, limited, guarded_send)
        if too_big and not started:  # pragma: no cover - app normally fails on truncated body
            await PlainTextResponse("Payload too large", status_code=413)(scope, receive, send)


class RequestObserver:
    """Request id, security headers, structured request log and Prometheus metrics."""

    def __init__(self, app: ASGIApp, settings: Settings, metrics, route_lookup) -> None:
        self.app = app
        self.hsts = settings.is_production and settings.cookie_secure
        self.metrics = metrics
        self.route_lookup = route_lookup  # (scope) -> route template string

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        incoming = headers.get("x-request-id", "")
        rid = incoming if RID_RE.match(incoming) else uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        status = 500
        path = scope.get("path", "")
        is_static = path.startswith("/static/")

        async def wrapped_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                h = MutableHeaders(scope=message)
                for k, v in STATIC_HEADERS.items():
                    h.setdefault(k, v)
                h["X-Request-Id"] = rid
                if self.hsts:
                    h.setdefault("Strict-Transport-Security", "max-age=31536000")
                if not is_static:  # static files set their own (immutable) caching
                    h["Cache-Control"] = "private, no-store"
                    h.setdefault("Vary", "Cookie")
                if "server" in h:
                    del h["server"]
            await send(message)

        try:
            await self.app(scope, receive, wrapped_send)
        finally:
            duration = time.perf_counter() - start
            route = self.route_lookup(scope)
            if path not in PROBE_PATHS:
                self.metrics.observe(scope.get("method", "GET"), route, status, duration)
                log.info(
                    "request",
                    extra={
                        "event": "request",
                        "method": scope.get("method"),
                        "route": route,
                        "status": status,
                        "duration_ms": round(duration * 1000, 1),
                    },
                )
            request_id_var.reset(token)


# --------------------------------------------------------------------------- CSRF

SESSION_COOKIE = "bed_session"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class Csrf:
    """Session-bound CSRF tokens.

    The session id is a random value in an HttpOnly, SameSite cookie. A token is a signed
    (session id, user id) pair, so it is useless in another browser session or for another
    user and expires. It is unrelated to the Access credential. Origin validation applies
    on top for every state-changing request.
    """

    def __init__(self, settings: Settings) -> None:
        self._ser = URLSafeTimedSerializer(settings.app_secret_key, salt="bed.csrf.v1")
        self._max_age = settings.csrf_max_age_seconds
        self.origin = settings.base_origin
        self.allowed_origins = {settings.base_origin}
        if not settings.is_production:
            self.allowed_origins |= {"http://localhost:8000", "http://127.0.0.1:8000"}

    @staticmethod
    def new_session_id() -> str:
        return secrets.token_urlsafe(24)

    def token(self, session_id: str, user_id: int) -> str:
        return self._ser.dumps([session_id, user_id])

    def verify(self, token: str | None, session_id: str | None, user_id: int) -> bool:
        if not token or not session_id:
            return False
        try:
            sid, uid = self._ser.loads(token, max_age=self._max_age)
        except (BadSignature, SignatureExpired):
            return False
        return hmac.compare_digest(str(sid), session_id) and uid == user_id

    def origin_ok(self, headers: Headers) -> bool:
        fetch_site = headers.get("sec-fetch-site")
        if fetch_site is not None and fetch_site not in ("same-origin", "none"):
            return False  # the browser itself says this is not a same-origin request
        origin = headers.get("origin")
        if origin and origin != "null":
            return origin.lower().rstrip("/") in self.allowed_origins
        if origin == "null":
            return False
        referer = headers.get("referer")
        if referer:
            p = urlsplit(referer)
            return f"{p.scheme}://{p.netloc}".lower() in self.allowed_origins
        return headers.get("sec-fetch-site") in ("same-origin", "none")


def sha256_short(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:10]
