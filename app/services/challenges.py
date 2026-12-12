"""Challenges: either person proposes, the other explicitly accepts before activation."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.db import utcnow
from app.domain import challenges as dom
from app.services.errors import NotFound, ServiceError
from app.services.loader import load_user


def get_for(s: Session, user_id: int, cid: int) -> m.Challenge:
    ch = s.get(m.Challenge, cid)
    if ch is None:
        raise NotFound("Nie znaleziono wyzwania.")
    members = {
        p.user_id
        for p in s.scalars(
            select(m.ChallengeParticipant).where(m.ChallengeParticipant.challenge_id == cid)
        )
    }
    if user_id not in members:
        raise NotFound("Nie znaleziono wyzwania.")  # existence is not revealed to outsiders
    return ch


def participants(s: Session, cid: int) -> list[m.ChallengeParticipant]:
    return list(
        s.scalars(
            select(m.ChallengeParticipant)
            .where(m.ChallengeParticipant.challenge_id == cid)
            .order_by(m.ChallengeParticipant.role.desc())
        )
    )


def propose(
    s: Session,
    proposer_id: int,
    invitee_id: int,
    title: str,
    rule: dict,
    start: date,
    end: date,
    reward: str,
    today: date,
    season_id: int | None = None,
) -> m.Challenge:
    title = title.strip()
    if not title or len(title) > 120:
        raise ServiceError("Nazwa wyzwania: od 1 do 120 znaków.")
    if proposer_id == invitee_id:
        raise ServiceError("Wyzwanie wymaga drugiej osoby.")
    if start < today:
        raise ServiceError("Wyzwanie nie może zaczynać się w przeszłości.")
    if end <= start or (end - start).days > 366:
        raise ServiceError("Koniec musi być po początku, a okres nie dłuższy niż rok.")
    errs = dom.validate_rule(rule, start, end)
    if errs:
        raise ServiceError(" ".join(errs))
    if len(reward) > 160:
        raise ServiceError("Nagroda: do 160 znaków.")
    ch = m.Challenge(
        proposer_id=proposer_id,
        title=title,
        start_date=start,
        end_date=end,
        rule=rule,
        reward=reward.strip(),
        status="proposed",
        season_id=season_id,
    )
    s.add(ch)
    s.flush()
    s.add(
        m.ChallengeParticipant(
            challenge_id=ch.id, user_id=proposer_id, role="proposer", accepted_at=utcnow()
        )
    )
    s.add(m.ChallengeParticipant(challenge_id=ch.id, user_id=invitee_id, role="invitee"))
    return ch


def _habit_for_common(s: Session, user_id: int, common_id: int) -> int | None:
    return s.scalar(
        select(m.Habit.id).where(
            m.Habit.user_id == user_id,
            m.Habit.common_habit_id == common_id,
            m.Habit.archived_at.is_(None),
        )
    )


def accept(s: Session, user_id: int, cid: int, today: date) -> m.Challenge:
    ch = get_for(s, user_id, cid)
    me = next(p for p in participants(s, cid) if p.user_id == user_id)
    if ch.status != "proposed":
        raise ServiceError("To wyzwanie nie czeka już na odpowiedź.")
    if me.role != "invitee":
        raise ServiceError("Zaproponowane wyzwanie musi zaakceptować druga osoba.")
    if ch.start_date < today:
        raise ServiceError("Termin startu już minął. Zaproponujcie wyzwanie z nową datą.")
    people = participants(s, cid)
    frozen = {
        "participants": [p.user_id for p in people],
        "start": ch.start_date.isoformat(),
        "end": ch.end_date.isoformat(),
        "rule": dict(ch.rule),
        "reward": ch.reward,
    }
    if ch.rule.get("kind") == "habit_days":
        mapping = {}
        for p in people:
            hid = _habit_for_common(s, p.user_id, ch.rule["common_habit_id"])
            if hid is None:
                raise ServiceError(
                    "Obie osoby muszą mieć aktywny nawyk powiązany z tym wspólnym nawykiem."
                )
            mapping[str(p.user_id)] = hid
        frozen["habits"] = mapping
    me.accepted_at = utcnow()
    ch.frozen, ch.status, ch.accepted_at = frozen, "active", utcnow()
    return ch


def decline(s: Session, user_id: int, cid: int) -> m.Challenge:
    ch = get_for(s, user_id, cid)
    if ch.status != "proposed":
        raise ServiceError("To wyzwanie nie czeka już na odpowiedź.")
    me = next(p for p in participants(s, cid) if p.user_id == user_id)
    ch.status = "declined" if me.role == "invitee" else "cancelled"
    return ch


def evaluate_challenge(s: Session, ch: m.Challenge, today: date) -> dom.ChallengeResult | None:
    if not ch.frozen:
        return None
    facts, ws = {}, {}
    for uid in ch.frozen["participants"]:
        u = s.get(m.User, uid)
        ws[uid] = u.week_start
        from datetime import timedelta

        since = date.fromisoformat(ch.frozen["start"]) - timedelta(days=500)
        facts[uid] = load_user(s, uid, today, u.week_start, since=since).facts
    return dom.evaluate(ch.frozen, facts, ws, today)


def close_finished(s: Session, today: date) -> int:
    """Store the outcome of challenges that ended with complete evidence."""
    n = 0
    for ch in s.scalars(
        select(m.Challenge).where(m.Challenge.status == "active", m.Challenge.end_date < today)
    ):
        res = evaluate_challenge(s, ch, today)
        if res and res.outcome in ("won", "not_won"):
            ch.status = "completed"
            ch.result = {
                "outcome": res.outcome,
                "at": utcnow().isoformat(),
                "participants": [vars(p) for p in res.participants],
            }
            n += 1
    return n
