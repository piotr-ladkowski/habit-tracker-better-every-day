"""Persist achievements idempotently and reconcile them after corrections."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models as m
from app.db import utcnow
from app.domain import achievements as dom
from app.domain.scoring import score_window
from app.services.loader import load_user


@dataclass
class ReconcileResult:
    created: int = 0
    revived: int = 0
    invalidated: int = 0


def _user_inputs(s: Session, user_id: int, today: date):
    u = s.get(m.User, user_id)
    loaded = load_user(s, user_id, today, u.week_start)
    facts = loaded.facts
    first = min((h.first_day for h in facts.habits if h.first_day), default=None)
    if first is None:
        return u, loaded, [], {}, [], []
    weeks = dom.weekly_scores(facts, first)
    heavy = {}
    for h in facts.habits:
        if any(v.weight == 5 for v in h.versions):
            heavy[h.id] = dom.weekly_scores(facts, h.first_day or first, {h.id})
    miles = [
        (g.id, ms.id, ms.done_on)
        for g in s.scalars(select(m.Goal).where(m.Goal.user_id == user_id))
        for ms in g.milestones
        if ms.done_on is not None
    ]
    seasons = []
    for sea in s.scalars(
        select(m.Season)
        .join(m.SeasonParticipant)
        .where(m.SeasonParticipant.user_id == user_id, m.Season.status == "completed")
    ):
        seasons.append(
            (
                sea.id,
                sea.start_date,
                sea.end_date,
                score_window(facts, sea.start_date, sea.end_date),
            )
        )
    return u, loaded, weeks, heavy, miles, seasons


def compute_all(
    s: Session, today: date, user_ids: list[int]
) -> dict[int | None, dict[str, dom.Award]]:
    per_user: dict[int | None, dict[str, dom.Award]] = {}
    weeks_by_user = {}
    for uid in user_ids:
        u, loaded, weeks, heavy, miles, seasons = _user_inputs(s, uid, today)
        per_user[uid] = dom.user_awards(uid, loaded.facts, weeks, heavy, miles, seasons)
        weeks_by_user[uid] = weeks
    team: dict[str, dom.Award] = {}
    if len(user_ids) >= 2:
        team = dom.team_awards(weeks_by_user[user_ids[0]], weeks_by_user[user_ids[1]])
    per_user[None] = team
    return per_user


def reconcile(s: Session, today: date) -> ReconcileResult:
    """Make stored awards equal to what the data now supports. Safe to run repeatedly."""
    users = list(s.scalars(select(m.User).order_by(m.User.id)))
    if not users:
        return ReconcileResult()
    result = ReconcileResult()
    desired = compute_all(s, today, [u.id for u in users][:2])
    existing = {a.occurrence_key: a for a in s.scalars(select(m.AchievementAward))}
    wanted: dict[str, dom.Award] = {}
    for awards in desired.values():
        wanted.update(awards)
    for key, a in wanted.items():
        row = existing.get(key)
        if row is None:
            try:
                with s.begin_nested():
                    s.add(
                        m.AchievementAward(
                            achievement_id=a.achievement_id,
                            scope=a.scope,
                            user_id=a.user_id if a.scope != "team" else None,
                            habit_id=a.habit_id,
                            occurrence_key=key,
                            unlocked_on=a.unlocked_on,
                            detail=a.detail,
                        )
                    )
                result.created += 1
            except IntegrityError:  # a concurrent reconcile inserted it first: idempotent
                pass
        elif row.invalidated_at is not None:
            row.invalidated_at = None
            row.unlocked_on = a.unlocked_on
            result.revived += 1
        elif row.unlocked_on != a.unlocked_on:
            row.unlocked_on = a.unlocked_on
    for key, row in existing.items():
        if key not in wanted and row.invalidated_at is None:
            row.invalidated_at = utcnow()  # facts changed; the award is kept as audit history
            result.invalidated += 1
    for u in users:
        u.achievements_dirty_from = None
    return result


def reconcile_if_dirty(db, today: date) -> ReconcileResult | None:
    """Run reconcile only when some write has marked a user's facts as changed."""
    with db.read() as s:
        dirty = s.scalar(
            select(m.User.id).where(m.User.achievements_dirty_from.is_not(None)).limit(1)
        )
        never = (
            s.scalar(select(m.AchievementAward.id).limit(1)) is None
            and s.scalar(select(m.Entry.id).limit(1)) is not None
        )
    if dirty is None and not never:
        return None
    with db.write() as s:
        return reconcile(s, today)


def list_awards(s: Session, user_id: int, limit: int = 12, include_invalid: bool = False):
    q = select(m.AchievementAward).where(
        (m.AchievementAward.user_id == user_id) | (m.AchievementAward.scope == "team")
    )
    if not include_invalid:
        q = q.where(m.AchievementAward.invalidated_at.is_(None))
    return list(
        s.scalars(
            q.order_by(m.AchievementAward.unlocked_on.desc(), m.AchievementAward.id.desc()).limit(
                limit
            )
        )
    )


CATALOG_NAMES = {k: v["name"] for k, v in dom.CATALOG.items()}
CATALOG_TEXT = {k: v["text"] for k, v in dom.CATALOG.items()}
