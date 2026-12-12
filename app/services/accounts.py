"""Preferences and the (provisioned) set of people."""

from __future__ import annotations

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.services.errors import ServiceError
from app.ui import ACCENTS


def initials_of(name: str) -> str:
    parts = [p for p in name.replace("-", " ").split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def update_preferences(
    s: Session,
    user_id: int,
    display_name: str,
    accent: str,
    timezone: str,
    theme: str,
    week_start: int,
    share_scores: bool,
) -> m.User:
    u = s.get(m.User, user_id)
    assert u is not None
    display_name = display_name.strip()
    if not 1 <= len(display_name) <= 60:
        raise ServiceError("Imię wyświetlane: od 1 do 60 znaków.")
    if accent not in ACCENTS:
        raise ServiceError("Nieprawidłowy kolor.")
    if theme not in ("system", "light", "dark"):
        raise ServiceError("Nieprawidłowy motyw.")
    if week_start not in (0, 6):
        raise ServiceError("Tydzień zaczyna się w poniedziałek albo w niedzielę.")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ServiceError("Nieznana strefa czasowa.") from exc
    taken = s.scalar(select(m.User.id).where(m.User.accent == accent, m.User.id != user_id))
    if taken is not None:
        raise ServiceError("Ten kolor ma już druga osoba. Wybierz inny, by łatwo Was odróżnić.")
    u.display_name, u.initials, u.accent = display_name, initials_of(display_name), accent
    u.timezone, u.theme, u.week_start, u.share_scores = timezone, theme, week_start, share_scores
    return u
