"""Unauthenticated operational endpoints. Internal only: nginx blocks them publicly."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse

from app.migrate import schema_compatible

router = APIRouter()

# Requests that came through Cloudflare carry these; probes and scrapes never do.
EDGE_HEADERS = ("cf-connecting-ip", "cf-ray", "cf-access-jwt-assertion")


def _internal(request: Request) -> bool:
    return not any(h in request.headers for h in EDGE_HEADERS)


@router.get("/healthz", include_in_schema=False)
def healthz(request: Request):
    if not _internal(request):
        return PlainTextResponse("not found", status_code=404)
    return PlainTextResponse("ok")


@router.get("/readyz", include_in_schema=False)
async def readyz(request: Request):
    if not _internal(request):
        return PlainTextResponse("not found", status_code=404)
    st = request.app.state
    if not getattr(st, "ready", False):
        return PlainTextResponse("starting", status_code=503)
    try:
        ok = await run_in_threadpool(lambda: (st.db.check(), schema_compatible(st.db))[1])
    except Exception:  # noqa: BLE001 - readiness never raises
        ok = False
    return PlainTextResponse("ready" if ok else "not ready", status_code=200 if ok else 503)


@router.get("/metrics", include_in_schema=False)
def metrics(request: Request):
    if not _internal(request):
        return PlainTextResponse("not found", status_code=404)
    body, ctype = request.app.state.metrics.render()
    return Response(body, media_type=ctype)


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Browsers ask for this path on their own (e.g. on a JSON export). No data, no auth."""
    from app.ui import STATIC_DIR  # noqa: PLC0415

    return FileResponse(
        STATIC_DIR / "icons" / "favicon.ico",
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=604800"},
    )
