"""Application factory: wiring only. Behaviour lives in services and the domain package."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from app import __version__
from app.auth import AccessVerifier, AuthError, JwksCache, http_jwks_fetcher
from app.config import Settings, get_settings
from app.db import Database
from app.deps import CsrfError
from app.logging_setup import configure_logging, log_event
from app.migrate import SchemaError, upgrade_database
from app.services.errors import ServiceError
from app.telemetry import Metrics, tracing
from app.ui import STATIC_DIR, render
from app.web_security import (
    SESSION_COOKIE,
    BodyLimit,
    Csrf,
    HostGuard,
    RequestObserver,
)

log = logging.getLogger("app")
SESSION_MAX_AGE = 30 * 24 * 3600


class FingerprintedStatic(StaticFiles):
    """Static files cache forever when requested with ``?v=<content hash>``."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code == 200:
            if b"v=" in scope.get("query_string", b""):
                resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                resp.headers["Cache-Control"] = "no-cache"
        return resp


def create_app(
    settings: Settings | None = None,
    *,
    jwks_fetcher=None,
    span_exporter=None,
    run_migrations: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    settings.validate_runtime()  # fail fast, never echoing secret values
    metrics = Metrics()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings)
        app.state.db = db
        app.state.ready = False
        if run_migrations:
            try:
                await run_in_threadpool(upgrade_database, settings, db)
            except SchemaError as exc:
                log_event("startup_failed", logging.CRITICAL, reason=str(exc))
                raise
        await run_in_threadpool(db.check)
        app.state.ready = True
        log_event("startup", version=__version__, outcome="ready")
        try:
            yield
        finally:
            app.state.ready = False
            await asyncio.to_thread(tracing.shutdown)
            db.dispose()
            log_event("shutdown", outcome="clean")

    app = FastAPI(
        title="Better Every Day",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,  # no Swagger/OpenAPI exposure
    )
    app.state.settings = settings
    app.state.metrics = metrics
    app.state.csrf = Csrf(settings)
    fetcher = jwks_fetcher or http_jwks_fetcher(settings)
    app.state.verifier = AccessVerifier(
        settings, JwksCache(fetcher, settings.jwks_cache_seconds, settings.jwks_min_refresh_seconds)
    )

    from app.routes import register_routes

    register_routes(app)
    app.mount("/static", FingerprintedStatic(directory=str(STATIC_DIR)), name="static")
    _install_handlers(app)

    def route_template(scope) -> str:
        route = scope.get("route")
        if route is not None and getattr(route, "path", None):
            return route.path
        if scope.get("path", "").startswith("/static/"):
            return "/static/{path}"
        return "unmatched"

    # Session cookie (CSRF binding) is issued by the outermost middleware.
    app.add_middleware(BodyLimit, max_bytes=settings.max_body_bytes)
    app.add_middleware(HostGuard, settings=settings)
    app.add_middleware(SessionCookie, settings=settings)
    app.add_middleware(
        RequestObserver, settings=settings, metrics=metrics, route_lookup=route_template
    )
    tracing.setup(settings, app, exporter=span_exporter)
    return app


class SessionCookie:
    """Give every browser an opaque session id used only to bind CSRF tokens."""

    def __init__(self, app, settings: Settings) -> None:
        self.app = app
        secure = settings.cookie_secure
        self.name = f"__Host-{SESSION_COOKIE}" if secure else SESSION_COOKIE
        self.flags = "; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if secure else "")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cookie = ""
        for k, v in scope["headers"]:
            if k == b"cookie":
                cookie = v.decode("latin-1")
                break
        sid = None
        for part in cookie.split(";"):
            name, _, val = part.strip().partition("=")
            if name == self.name and 16 <= len(val) <= 64:
                sid = val
        issue = sid is None
        if issue:
            sid = Csrf.new_session_id()
        scope["bed.session_id"] = sid

        async def send_wrapper(message):
            if (
                issue
                and message["type"] == "http.response.start"
                and scope["path"] not in ("/healthz", "/readyz", "/metrics")
            ):
                headers = list(message.get("headers", []))
                headers.append(
                    (
                        b"set-cookie",
                        f"{self.name}={sid}; Max-Age={SESSION_MAX_AGE}{self.flags}".encode(
                            "latin-1"
                        ),
                    )
                )
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _install_handlers(app: FastAPI) -> None:
    def wants_fragment(request: Request) -> bool:
        return request.headers.get("hx-request") == "true"

    def error_response(request: Request, status: int, message: str, extra=None):
        headers = {"X-Bed-Message": _ascii(message), **(extra or {})}
        if wants_fragment(request):
            return PlainTextResponse(message, status_code=status, headers=headers)
        return render(request, "error.html", None, status=status, message=message, code=status)

    @app.exception_handler(AuthError)
    async def _auth(request: Request, exc: AuthError):
        msg = (
            "Sesja wygasła lub jest nieprawidłowa. Odśwież stronę, aby zalogować się ponownie."
            if exc.status == 401
            else "Brak dostępu do tej aplikacji."
        )
        return error_response(request, exc.status, msg, {"X-Bed-Auth": "required"})

    @app.exception_handler(CsrfError)
    async def _csrf(request: Request, exc: CsrfError):
        return error_response(
            request,
            403,
            "Formularz wygasł. Odśwież stronę i spróbuj ponownie.",
            {"X-Bed-Csrf": "invalid"},
        )

    @app.exception_handler(ServiceError)
    async def _service(request: Request, exc: ServiceError):
        return error_response(request, exc.status, exc.message)

    @app.exception_handler(OperationalError)
    async def _locked(request: Request, exc: OperationalError):
        locked = "locked" in str(exc.orig).lower() or "busy" in str(exc.orig).lower()
        app.state.metrics.save_failures.labels("locked" if locked else "db_error").inc()
        log_event(
            "db_error",
            logging.ERROR,
            reason="locked" if locked else "db",
            error_type=type(exc.orig).__name__,
        )
        return error_response(
            request,
            503,
            "Baza jest chwilowo zajęta. Nic nie zostało zapisane: spróbuj ponownie.",
            {"Retry-After": "2"},
        )

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        # Never echo the submitted values back: they may be private notes.
        fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")})
        log_event("validation_error", logging.INFO, category=",".join(fields)[:120])
        return error_response(
            request, 400, "Nie udało się odczytać formularza. Odśwież stronę i spróbuj ponownie."
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        msg = "Nie znaleziono strony." if exc.status_code == 404 else "Błąd żądania."
        return error_response(request, exc.status_code, msg)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log_event("unhandled_error", logging.ERROR, error_type=type(exc).__name__)
        return error_response(request, 500, "Coś poszło nie tak. Spróbuj ponownie za chwilę.")


def _ascii(message: str) -> str:
    from urllib.parse import quote

    return quote(message, safe=" .,:;!?-()")


def static_dir() -> Path:
    return STATIC_DIR
