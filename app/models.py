"""Relational schema. Facts are persisted; statistics are always derived.

Dates named ``*_date`` / ``start_date`` are *local activity dates* (what the user meant),
stored independently from the UTC timestamps that record when something was written.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.db import UTCDateTime, utcnow

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    from sqlalchemy import MetaData

    metadata = MetaData(naming_convention=NAMING)


def _ts() -> Mapped[datetime]:
    return mapped_column(UTCDateTime, default=utcnow, nullable=False)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("iss", "sub", name="uq_users_iss_sub"),
        CheckConstraint("theme IN ('system','light','dark')", name="theme"),
        CheckConstraint("week_start IN (0, 6)", name="week_start"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    # Bound on first successful login; never changes except through the `rebind-user` CLI.
    iss: Mapped[str | None] = mapped_column(String(255))
    sub: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(60))
    initials: Mapped[str] = mapped_column(String(3))
    accent: Mapped[str] = mapped_column(String(16), default="blue")
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Warsaw")
    theme: Mapped[str] = mapped_column(String(8), default="system")
    week_start: Mapped[int] = mapped_column(Integer, default=0)
    share_scores: Mapped[bool] = mapped_column(Boolean, default=True)
    achievements_dirty_from: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = _ts()


class CommonHabit(Base):
    """Explicit link between two people's independently customised habits."""

    __tablename__ = "common_habits"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _ts()


class Habit(Base):
    __tablename__ = "habits"
    __table_args__ = (
        Index("ix_habits_user", "user_id", "archived_at"),
        CheckConstraint("kind IN ('build','quit')", name="kind"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    common_habit_id: Mapped[int | None] = mapped_column(ForeignKey("common_habits.id"))
    template_key: Mapped[str | None] = mapped_column(String(32))
    # Presentation only, never part of scoring, so not versioned.
    # build = do something; quit = refrain from something (a clean day is a "full" entry).
    kind: Mapped[str] = mapped_column(String(8), default="build")
    icon: Mapped[str] = mapped_column(String(40), default="")  # "l:<lucide>" or "e:<emoji>"
    link_url: Mapped[str] = mapped_column(String(500), default="")
    link_label: Mapped[str] = mapped_column(String(60), default="")
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = _ts()
    versions: Mapped[list[HabitVersion]] = relationship(
        back_populates="habit", order_by="HabitVersion.effective_from, HabitVersion.id"
    )


class HabitVersion(Base):
    """Immutable, effective-dated rules. A later row (date, then id) supersedes an earlier one."""

    __tablename__ = "habit_versions"
    __table_args__ = (
        CheckConstraint("weight BETWEEN 1 AND 5", name="weight"),
        CheckConstraint("schedule IN ('daily','weekdays','weekly','monthly')", name="schedule"),
        CheckConstraint("target_n BETWEEN 1 AND 31", name="target_n"),
        CheckConstraint("min_credit > 0 AND min_credit < 1", name="min_credit"),
        CheckConstraint("stage IN ('building','stabilizing','maintaining')", name="stage"),
        CheckConstraint("visibility IN ('shared','private')", name="visibility"),
        Index("ix_habit_versions_lookup", "habit_id", "effective_from", "id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id"))
    effective_from: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = _ts()
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(40), default="")
    stage: Mapped[str] = mapped_column(String(12), default="building")
    weight: Mapped[int] = mapped_column(Integer, default=3)
    schedule: Mapped[str] = mapped_column(String(10), default="daily")
    weekdays: Mapped[int] = mapped_column(Integer, default=0)  # bit 0 = Monday
    target_n: Mapped[int] = mapped_column(Integer, default=1)
    min_credit: Mapped[float] = mapped_column(Float, default=0.5)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    minimum_text: Mapped[str] = mapped_column(String(160), default="")
    full_text: Mapped[str] = mapped_column(String(160), default="")
    measure_unit: Mapped[str | None] = mapped_column(String(20))
    min_threshold: Mapped[float | None] = mapped_column(Float)
    full_threshold: Mapped[float | None] = mapped_column(Float)
    identity: Mapped[str] = mapped_column(String(160), default="")
    motivation: Mapped[str] = mapped_column(Text, default="")
    trigger: Mapped[str] = mapped_column(String(200), default="")
    context: Mapped[str] = mapped_column(String(200), default="")
    obstacle: Mapped[str] = mapped_column(String(200), default="")
    fallback: Mapped[str] = mapped_column(String(200), default="")
    visibility: Mapped[str] = mapped_column(String(8), default="shared")
    habit: Mapped[Habit] = relationship(back_populates="versions")


class Entry(Base):
    __tablename__ = "entries"
    __table_args__ = (
        UniqueConstraint("habit_id", "local_date", name="uq_entries_habit_date"),
        CheckConstraint("state IN ('full','minimum','missed')", name="state"),
        Index("ix_entries_user_date", "user_id", "local_date"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    local_date: Mapped[date] = mapped_column(Date)
    state: Mapped[str] = mapped_column(String(8))
    version_id: Mapped[int] = mapped_column(ForeignKey("habit_versions.id"))
    value: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(Text)
    note_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class EntryEvent(Base):
    """Append-only correction history. Survives undo (the entry row itself is deleted)."""

    __tablename__ = "entry_events"
    __table_args__ = (Index("ix_entry_events_habit_date", "habit_id", "local_date"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    local_date: Mapped[date] = mapped_column(Date)
    old_state: Mapped[str | None] = mapped_column(String(8))
    new_state: Mapped[str | None] = mapped_column(String(8))
    at: Mapped[datetime] = _ts()


class Pause(Base):
    __tablename__ = "pauses"
    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="range"),
        Index("ix_pauses_user", "user_id", "start_date"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    habit_id: Mapped[int | None] = mapped_column(ForeignKey("habits.id"))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(120), default="")
    retroactive: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Confirmation(Base):
    __tablename__ = "confirmations"
    __table_args__ = (UniqueConstraint("habit_id", "period_start", name="uq_confirm_period"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    period_start: Mapped[date] = mapped_column(Date)
    confirmed_at: Mapped[datetime] = _ts()


class AuditLog(Base):
    """Explicit, owner-initiated corrections that could change past results."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    at: Mapped[datetime] = _ts()
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class Goal(Base):
    __tablename__ = "goals"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('numeric','binary','project','milestone','qualitative')", name="kind"
        ),
        CheckConstraint("direction IN ('increase','decrease')", name="direction"),
        CheckConstraint("status IN ('active','paused','done','dropped')", name="status"),
        CheckConstraint("visibility IN ('shared','private')", name="visibility"),
        CheckConstraint("weight BETWEEN 1 AND 5", name="weight"),
        Index("ix_goals_user", "user_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    season_id: Mapped[int | None] = mapped_column(ForeignKey("seasons.id"))
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(40), default="")
    motivation: Mapped[str] = mapped_column(Text, default="")
    weight: Mapped[int] = mapped_column(Integer, default=3)
    kind: Mapped[str] = mapped_column(String(12), default="numeric")
    direction: Mapped[str] = mapped_column(String(8), default="increase")
    unit: Mapped[str] = mapped_column(String(20), default="")
    criteria: Mapped[str] = mapped_column(Text, default="")
    start_date: Mapped[date] = mapped_column(Date)
    deadline: Mapped[date | None] = mapped_column(Date)
    initial_value: Mapped[float | None] = mapped_column(Float)
    current_value: Mapped[float | None] = mapped_column(Float)
    target_value: Mapped[float | None] = mapped_column(Float)
    next_action: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(8), default="active")
    visibility: Mapped[str] = mapped_column(String(8), default="private")
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    milestones: Mapped[list[GoalMilestone]] = relationship(
        order_by="GoalMilestone.position, GoalMilestone.id", cascade="all, delete-orphan"
    )
    updates: Mapped[list[GoalUpdate]] = relationship(
        order_by="GoalUpdate.id", cascade="all, delete-orphan"
    )


class GoalMilestone(Base):
    __tablename__ = "goal_milestones"
    id: Mapped[int] = mapped_column(primary_key=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    position: Mapped[int] = mapped_column(Integer, default=0)
    target_date: Mapped[date | None] = mapped_column(Date)
    done_on: Mapped[date | None] = mapped_column(Date)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class GoalUpdate(Base):
    """Timestamped progress history."""

    __tablename__ = "goal_updates"
    __table_args__ = (Index("ix_goal_updates_goal", "goal_id", "at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id", ondelete="CASCADE"))
    at: Mapped[datetime] = _ts()
    local_date: Mapped[date] = mapped_column(Date)
    value: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str] = mapped_column(Text, default="")
    event: Mapped[str] = mapped_column(String(24), default="progress")


class HabitGoal(Base):
    __tablename__ = "habit_goals"
    habit_id: Mapped[int] = mapped_column(
        ForeignKey("habits.id", ondelete="CASCADE"), primary_key=True
    )
    goal_id: Mapped[int] = mapped_column(
        ForeignKey("goals.id", ondelete="CASCADE"), primary_key=True
    )


class Season(Base):
    __tablename__ = "seasons"
    __table_args__ = (
        CheckConstraint("end_date > start_date", name="range"),
        CheckConstraint("status IN ('planned','active','completed')", name="status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10), default="active")
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    final_stats: Mapped[dict | None] = mapped_column(JSON)
    review_summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _ts()
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class SeasonParticipant(Base):
    __tablename__ = "season_participants"
    season_id: Mapped[int] = mapped_column(
        ForeignKey("seasons.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint("user_id", "week_start", name="uq_reviews_user_week"),
        CheckConstraint("status IN ('draft','done')", name="status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    week_start: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(6), default="draft")
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Assessment(Base):
    """Optional automaticity check (remembering, naturalness, effort), never a daily duty."""

    __tablename__ = "assessments"
    __table_args__ = (
        CheckConstraint(
            "remembers BETWEEN 1 AND 5 AND natural BETWEEN 1 AND 5 AND effort BETWEEN 1 AND 5",
            name="scale",
        ),
        Index("ix_assessments_habit", "habit_id", "local_date"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id"))
    local_date: Mapped[date] = mapped_column(Date)
    remembers: Mapped[int] = mapped_column(Integer)
    natural: Mapped[int] = mapped_column(Integer)
    effort: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _ts()


class CheckIn(Base):
    """Energy/mood/reflection. Always private: never shared, never part of any score."""

    __tablename__ = "checkins"
    __table_args__ = (
        UniqueConstraint("user_id", "local_date", name="uq_checkins_user_date"),
        CheckConstraint(
            "(energy IS NULL OR energy BETWEEN 1 AND 5) AND (mood IS NULL OR mood BETWEEN 1 AND 5)",
            name="scale",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    local_date: Mapped[date] = mapped_column(Date)
    energy: Mapped[int | None] = mapped_column(Integer)
    mood: Mapped[int | None] = mapped_column(Integer)
    reflection: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Challenge(Base):
    __tablename__ = "challenges"
    __table_args__ = (
        CheckConstraint("end_date > start_date", name="range"),
        CheckConstraint(
            "status IN ('proposed','active','declined','cancelled','completed')", name="status"
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    proposer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    season_id: Mapped[int | None] = mapped_column(ForeignKey("seasons.id"))
    title: Mapped[str] = mapped_column(String(120))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    rule: Mapped[dict] = mapped_column(JSON)  # {"kind": ..., "threshold": ..., ...}
    reward: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(10), default="proposed")
    frozen: Mapped[dict | None] = mapped_column(JSON)  # participants, dates, rules at acceptance
    result: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = _ts()
    accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ChallengeParticipant(Base):
    __tablename__ = "challenge_participants"
    challenge_id: Mapped[int] = mapped_column(
        ForeignKey("challenges.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(10))  # proposer | invitee
    accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AchievementAward(Base):
    __tablename__ = "achievement_awards"
    __table_args__ = (UniqueConstraint("occurrence_key", name="uq_awards_occurrence"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    achievement_id: Mapped[str] = mapped_column(String(32))
    scope: Mapped[str] = mapped_column(String(8))  # habit | user | team
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    habit_id: Mapped[int | None] = mapped_column(ForeignKey("habits.id"))
    occurrence_key: Mapped[str] = mapped_column(String(120))
    unlocked_on: Mapped[date] = mapped_column(Date)
    unlocked_at: Mapped[datetime] = _ts()
    invalidated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class SettingsKV(Base):
    """Tiny key/value store for operational facts (e.g. last backup outcome)."""

    __tablename__ = "app_state"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
