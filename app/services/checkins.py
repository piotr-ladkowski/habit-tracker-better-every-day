"""Optional daily check-in. Private by design: never shared, never scored."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.services.errors import ServiceError


def get(s: Session, user_id: int, d: date) -> m.CheckIn | None:
    return s.scalar(
        select(m.CheckIn).where(m.CheckIn.user_id == user_id, m.CheckIn.local_date == d)
    )


def save(
    s: Session,
    user_id: int,
    d: date,
    today: date,
    energy: int | None,
    mood: int | None,
    reflection: str,
) -> m.CheckIn:
    if d > today:
        raise ServiceError("Nie można zapisać przyszłej daty.")
    for v in (energy, mood):
        if v is not None and not 1 <= v <= 5:
            raise ServiceError("Energia i nastrój: skala od 1 do 5.")
    if len(reflection) > 1000:
        raise ServiceError("Refleksja jest za długa (do 1000 znaków).")
    c = get(s, user_id, d)
    if c is None:
        c = m.CheckIn(user_id=user_id, local_date=d)
        s.add(c)
    c.energy, c.mood, c.reflection = energy, mood, reflection.strip()
    s.flush()
    return c
