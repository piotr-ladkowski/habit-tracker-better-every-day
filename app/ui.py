"""Template environment and Polish presentation helpers. Rounding happens here only."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

BASE = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE / "templates"
STATIC_DIR = BASE / "static"

WEEKDAYS = ["poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela"]
WEEKDAYS_SHORT = ["pon", "wt", "śr", "czw", "pt", "sob", "niedz"]
WEEKDAYS_INITIAL = ["P", "W", "Ś", "C", "P", "S", "N"]
MONTHS_GEN = [
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
]
MONTHS_NOM = [
    "styczeń",
    "luty",
    "marzec",
    "kwiecień",
    "maj",
    "czerwiec",
    "lipiec",
    "sierpień",
    "wrzesień",
    "październik",
    "listopad",
    "grudzień",
]
MONTHS_SHORT = ["sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paź", "lis", "gru"]

ACCENTS = {
    "blue": "Niebieski",
    "teal": "Morski",
    "orange": "Pomarańczowy",
    "violet": "Fioletowy",
    "rose": "Różowy",
    "olive": "Oliwkowy",
}

# English score names stay as the product's vocabulary; each is glossed identically everywhere.
SCORE_GLOSS = {
    "habit": (
        "Habit Score",
        "jakość realizacji: pełne zaliczenia liczą się w całości, minimum częściowo",
    ),
    "consistency": (
        "Consistency Score",
        "regularność: każde zaliczenie, także minimum, liczy się w całości",
    ),
    "team": ("Team Score", "średnia Habit Score obu osób, z równym wpływem każdej"),
    "comeback": (
        "Comeback Rate",
        "jak często po potwierdzonym pominięciu wracasz przy następnej okazji",
    ),
}


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n == 1:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def fmt_date(d: date | None) -> str:
    if d is None:
        return "—"
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS_GEN[d.month - 1]} {d.year}"


def fmt_short(d: date | None) -> str:
    if d is None:
        return "—"
    return f"{d.day} {MONTHS_SHORT[d.month - 1]}"


def fmt_range(a: date, b: date) -> str:
    if a == b:
        return fmt_short(a)
    if a.year == b.year:
        if a.month == b.month:
            return f"{a.day}–{b.day} {MONTHS_SHORT[a.month - 1]} {a.year}"
        return f"{fmt_short(a)} – {fmt_short(b)} {a.year}"
    return f"{fmt_short(a)} {a.year} – {fmt_short(b)} {b.year}"


def fmt_pct(x: float | None, digits: int = 0) -> str:
    if x is None:
        return "N/A"
    return f"{x:.{digits}f}".replace(".", ",") + "%"


def fmt_num(x: float | None, digits: int = 1) -> str:
    if x is None:
        return "—"
    s = f"{x:.{digits}f}".rstrip("0").rstrip(".") if digits else f"{x:.0f}"
    return s.replace(".", ",")


def fmt_pp(x: float | None) -> str:
    if x is None:
        return "N/A"
    sign = "+" if x > 0.05 else "−" if x < -0.05 else "±"
    return f"{sign}{abs(x):.1f}".replace(".", ",") + " pp"


def trend_symbol(x: float | None) -> str:
    if x is None:
        return "·"
    return "▲" if x > 0.05 else "▼" if x < -0.05 else "■"


def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:10]


class Assets:
    """Fingerprinted static URLs: ``/static/app.css?v=<hash>`` cached immutably."""

    def __init__(self) -> None:
        self._cache: dict[str, str] = {}

    def url(self, name: str) -> str:
        if name not in self._cache:
            p = STATIC_DIR / name
            self._cache[name] = (
                f"/static/{name}?v={_hash_file(p)}" if p.exists() else f"/static/{name}"
            )
        return self._cache[name]


assets = Assets()


def svg_data_uri(name: str) -> str:
    """An SVG as a ``data:`` URI (allowed by ``img-src 'self' data:``): no extra request."""
    from urllib.parse import quote

    p = STATIC_DIR / name
    if not p.exists():
        return ""
    svg = " ".join(p.read_text().split()).replace('"', "'")
    return "data:image/svg+xml," + quote(svg, safe=" '/:=;,.-()")


def build_templates() -> Jinja2Templates:
    t = Jinja2Templates(directory=str(TEMPLATES_DIR))
    env = t.env
    env.autoescape = True
    env.globals.update(
        static=assets.url,
        FAVICON=svg_data_uri("icons/logo.svg"),
        WEEKDAYS=WEEKDAYS,
        WEEKDAYS_SHORT=WEEKDAYS_SHORT,
        WEEKDAYS_INITIAL=WEEKDAYS_INITIAL,
        ACCENTS=ACCENTS,
        SCORE_GLOSS=SCORE_GLOSS,
        MONTHS_NOM=MONTHS_NOM,
    )
    env.filters.update(
        date=fmt_date,
        short=fmt_short,
        pct=fmt_pct,
        pp=fmt_pp,
        num=fmt_num,
        trend=trend_symbol,
        plural=lambda n, a, b, c: plural(n, a, b, c),
        isodate=lambda d: d.isoformat() if d else "",
        nl2br=lambda s: Markup("<br>").join(Markup.escape(line) for line in (s or "").splitlines()),
    )
    env.globals["fmt_range"] = fmt_range
    from app import icons
    from app.links import is_video, link_host

    env.filters.update(linkhost=link_host, isvideo=is_video)
    env.globals.update(
        parse_icon=icons.parse,
        ICON_GROUPS=icons.PRESET_GROUPS,
        PRESET_EMOJI=icons.PRESET_EMOJI,
    )
    from app.services.achievements import CATALOG_NAMES, CATALOG_TEXT

    env.globals.update(ACH_NAMES=CATALOG_NAMES, ACH_TEXT=CATALOG_TEXT)
    return t


templates = build_templates()


def render(request: Request, name: str, ctx=None, status: int = 200, **kw):
    data = {"request": request, "ctx": ctx, **kw}
    return templates.TemplateResponse(request, name, data, status_code=status)
