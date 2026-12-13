"""Links attached to habits (a meditation video, a playlist, an article)."""

from __future__ import annotations

from urllib.parse import urlsplit

MAX_URL = 500


def normalize_url(raw: str) -> str | None:
    """``""`` for empty, a safe absolute http(s) URL, or ``None`` when invalid.

    Only http and https: a stored ``javascript:`` or ``data:`` URL would run in the browser
    of whoever clicks it.
    """
    url = (raw or "").strip()
    if not url:
        return ""
    if len(url) > MAX_URL or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    if "." not in parts.hostname and parts.hostname != "localhost":
        return None
    return url if len(url) <= MAX_URL else None


def link_host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def is_video(url: str) -> bool:
    return link_host(url) in {"youtube.com", "m.youtube.com", "youtu.be", "vimeo.com"}
