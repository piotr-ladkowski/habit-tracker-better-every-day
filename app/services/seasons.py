"""Seasons: planning cycles (12 weeks by default) shared by both people with independent plans."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.db import utcnow
from app.domain.scoring import score_window
from app.services.errors import NotFound, ServiceError
from app.services.loader import load_user

DEFAULT_SETTINGS = {"weeks": 12, "min_credit_pct": 50, "target_pct": 85}
PHASES = [  # (name, share of the season ends at, guidance)
    (
        "Fundament",
        2 / 12,
        "Ustal cue, miejsce i wersję minimalną. Cel: zacząć, nie być doskonałym.",
    ),
    ("Konsekwencja", 6 / 12, "Powtarzaj. Gdy coś się nie uda, następnym razem zrób minimum."),
    (
        "Rozwój",
        10 / 12,
        "Jeśli nawyk jest stabilny, możesz go lekko rozbudować. To opcja, nie wymóg.",
    ),
    (
        "Mistrzostwo i przegląd",
        12 / 12,
        "Podsumuj, co działa. Zdecyduj, co zostaje, a co się zmienia.",
    ),
]


def season_phase(week_index: int, total_weeks: int) -> tuple[str, str]:
    """Phase of a 1-based week index. Boundaries scale proportionally for other lengths.
    Phases are guidance only: they never force harder habits."""
    for name, share, text in PHASES:
        if week_index <= math.ceil(total_weeks * share):
            return name, text
    return PHASES[-1][0], PHASES[-1][2]


def current_season(s: Session, today: date) -> m.Season | None:
    return s.scalar(
        select(m.Season)
        .where(m.Season.status == "active", m.Season.start_date <= today)
        .order_by(m.Season.start_date.desc())
        .limit(1)
    )


def create_season(
    s: Session,
    name: str,
    start: date,
    weeks: int,
    user_ids: list[int],
    min_credit_pct: int = 50,
    target_pct: int = 85,
) -> m.Season:
    name = name.strip()
    if not name or len(name) > 80:
        raise ServiceError("Nazwa sezonu: od 1 do 80 znaków.")
    if not 4 <= weeks <= 26:
        raise ServiceError("Sezon trwa od 4 do 26 tygodni (domyślnie 12).")
    if not 10 <= min_credit_pct <= 90 or not 50 <= target_pct <= 100:
        raise ServiceError("Ustawienia sezonu poza dozwolonym zakresem.")
    end = start + timedelta(weeks=weeks) - timedelta(days=1)
    overlap = s.scalar(
        select(m.Season.id).where(
            m.Season.status != "completed", m.Season.start_date <= end, m.Season.end_date >= start
        )
    )
    if overlap is not None:
        raise ServiceError("Ten okres nakłada się na inny trwający sezon.")
    sea = m.Season(
        name=name,
        start_date=start,
        end_date=end,
        status="active",
        settings={"weeks": weeks, "min_credit_pct": min_credit_pct, "target_pct": target_pct},
    )
    s.add(sea)
    s.flush()
    for uid in user_ids:
        s.add(m.SeasonParticipant(season_id=sea.id, user_id=uid))
    return sea


def get_member(s: Session, user_id: int, season_id: int) -> m.Season:
    sea = s.get(m.Season, season_id)
    ok = (
        sea is not None
        and s.scalar(
            select(m.SeasonParticipant.user_id).where(
                m.SeasonParticipant.season_id == season_id, m.SeasonParticipant.user_id == user_id
            )
        )
        is not None
    )
    if not ok:
        raise NotFound("Nie znaleziono sezonu.")
    return sea


@dataclass
class SeasonPerson:
    user_id: int
    habit_score: float | None
    consistency_score: float | None
    completeness: float | None
    state: str
    final: bool


def season_stats(s: Session, sea: m.Season, today: date, viewer_id: int) -> list[SeasonPerson]:
    out = []
    for p in s.scalars(select(m.SeasonParticipant).where(m.SeasonParticipant.season_id == sea.id)):
        u = s.get(m.User, p.user_id)
        if p.user_id != viewer_id and not u.share_scores:
            continue
        loaded = load_user(
            s, p.user_id, today, u.week_start, since=sea.start_date - timedelta(days=40)
        )
        end = min(sea.end_date, today)
        if sea.start_date > today:
            out.append(SeasonPerson(p.user_id, None, None, None, "no_data", False))
            continue
        ws = score_window(loaded.facts, sea.start_date, sea.end_date)
        _ = end
        out.append(
            SeasonPerson(
                p.user_id,
                ws.habit_score,
                ws.consistency_score,
                ws.completeness,
                ws.state,
                ws.is_final,
            )
        )
    return out


def complete_season(
    s: Session, user_id: int, season_id: int, summary: str, today: date
) -> m.Season:
    sea = get_member(s, user_id, season_id)
    if sea.status == "completed":
        raise ServiceError("Sezon jest już zakończony.")
    if len(summary) > 4000:
        raise ServiceError("Podsumowanie jest za długie.")
    stats = {}
    for sp in season_stats(s, sea, today, user_id):
        stats[str(sp.user_id)] = {
            "habit_score": sp.habit_score,
            "consistency_score": sp.consistency_score,
            "completeness": sp.completeness,
            "final": sp.final,
        }
    sea.status, sea.completed_at = "completed", utcnow()
    sea.final_stats = {"saved_on": today.isoformat(), "people": stats}
    sea.review_summary = summary.strip()
    for u in s.scalars(select(m.User)):  # season achievements depend on completion
        u.achievements_dirty_from = sea.start_date
    return sea
