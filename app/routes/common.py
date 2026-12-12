"""Shared helpers for route modules."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import Request
from fastapi.responses import HTMLResponse

from app.ui import render


def fragment(request: Request, template: str, ctx, status: int = 200, headers=None, **kw):
    """Render an HTMX fragment. The marker header lets the browser refuse to swap anything
    else (for example a login page returned after the Access session expired)."""
    resp = render(request, template, ctx, status=status, **kw)
    resp.headers["X-Bed-Fragment"] = "1"
    for k, v in (headers or {}).items():
        resp.headers[k] = v
    return resp


def clamp_day(d: date | None, today: date) -> date:
    return today if d is None or d > today else d


def parse_optional_float(raw: str | None) -> float | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        v = float(raw.replace(",", "."))
    except ValueError:
        return None
    return v if abs(v) < 1e9 else None


def prev_next(day: date, today: date) -> tuple[date, date | None]:
    nxt = day + timedelta(days=1)
    return day - timedelta(days=1), (nxt if nxt <= today else None)


__all__ = ["HTMLResponse", "clamp_day", "fragment", "parse_optional_float", "prev_next"]
