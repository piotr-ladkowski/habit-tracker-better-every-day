"""The scoring contract. One deterministic module used by every view, challenge and export.

Definitions (see docs/scoring.md for worked examples):

    habit rate       = min(1, E / T)             E = credits earned, T = target
    consistency rate = min(1, Q / T)             Q = qualifying repetitions (Full or Minimum)
    Habit Score      = 100 * sum(weight * habit rate) / sum(weight)
    Consistency      = same weighted mean over consistency rates
    Team Score       = (Habit Score A + Habit Score B) / 2

Rounding happens only in presentation code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app.domain.schedule import (
    CONFIRMED_SHORT,
    INCOMPLETE,
    MET,
    Facts,
    QuotaPeriod,
    fixed_opportunities,
    open_quotas,
    quota_periods_ending_in,
)
from app.domain.types import FULL, MINIMUM, MISSED


@dataclass(frozen=True)
class Segment:
    """A slice of one habit with constant rules: a version's fixed days, or one quota period."""

    habit_id: int
    key: str
    weight: float
    target: int
    credit: float  # E
    qualifying: int  # Q (already capped to the target)

    @property
    def habit_rate(self) -> float:
        return min(1.0, self.credit / self.target) if self.target else 0.0

    @property
    def consistency_rate(self) -> float:
        return min(1.0, self.qualifying / self.target) if self.target else 0.0


@dataclass
class HabitStats:
    habit_id: int
    segments: list[Segment] = field(default_factory=list)
    full: int = 0
    minimum: int = 0
    missed: int = 0
    unlogged: int = 0  # due fixed days with no evidence
    due_items: int = 0  # fixed opportunities + closed quotas
    resolved_items: int = 0  # recorded days + resolved quotas
    closed_quotas: list[QuotaPeriod] = field(default_factory=list)
    open_quotas: list[QuotaPeriod] = field(default_factory=list)

    @property
    def target(self) -> int:
        return sum(s.target for s in self.segments)

    @property
    def credit(self) -> float:
        return sum(s.credit for s in self.segments)

    @property
    def qualifying(self) -> int:
        return sum(s.qualifying for s in self.segments)

    @property
    def habit_rate(self) -> float | None:
        t = self.target
        return sum(s.target * s.habit_rate for s in self.segments) / t if t else None

    @property
    def consistency_rate(self) -> float | None:
        t = self.target
        return sum(s.target * s.consistency_rate for s in self.segments) / t if t else None

    @property
    def completeness(self) -> float | None:
        return self.resolved_items / self.due_items if self.due_items else None


@dataclass
class WindowScore:
    start: date
    end: date
    today: date
    habit_score: float | None
    consistency_score: float | None
    due_items: int
    resolved_items: int
    habits: dict[int, HabitStats]
    open_quota_list: list[QuotaPeriod]

    @property
    def completeness(self) -> float | None:
        """Share of due evidence that is recorded/resolved. Separate from success."""
        return self.resolved_items / self.due_items if self.due_items else None

    @property
    def is_complete(self) -> bool:
        return self.resolved_items == self.due_items

    @property
    def is_final(self) -> bool:
        """Final only once the window is over and every due item is resolved."""
        return self.end < self.today and self.is_complete and self.due_items > 0

    @property
    def state(self) -> str:
        if self.due_items == 0:
            return "no_data"
        if self.end >= self.today:
            return "open"
        return "final" if self.is_complete else "incomplete"


def _habit_stats(facts: Facts, habit, start: date, end: date) -> HabitStats:
    stats = HabitStats(habit.id)

    # --- fixed schedules: one segment per version, counted over due opportunities
    by_version: dict[int, list] = {}
    for opp in fixed_opportunities(facts, habit, start, end):
        by_version.setdefault(opp.version.id, []).append(opp)
    for vid, opps in by_version.items():
        v = opps[0].version
        credit = 0.0
        q = 0
        for opp in opps:
            state = facts.state_on(habit.id, opp.day)
            if state == FULL:
                credit += 1.0
                q += 1
                stats.full += 1
            elif state == MINIMUM:
                credit += v.min_credit
                q += 1
                stats.minimum += 1
            elif state == MISSED:
                stats.missed += 1
            else:
                stats.unlogged += 1
        stats.due_items += len(opps)
        stats.segments.append(Segment(habit.id, f"v{vid}", v.weight, len(opps), credit, q))
    # recorded fixed days = full + minimum + missed
    stats.resolved_items += stats.full + stats.minimum + stats.missed

    # --- flexible quotas: closed periods are attributed once, by end date
    for quota in quota_periods_ending_in(facts, habit, start, end):
        if quota.target == 0:
            continue
        if quota.status == "open":
            continue  # shown separately, never scored
        stats.closed_quotas.append(quota)
        stats.due_items += 1
        if quota.status in (MET, CONFIRMED_SHORT):
            stats.resolved_items += 1
        stats.full += quota.full
        stats.minimum += quota.minimum
        key = f"{quota.period.kind[0]}{quota.period.start.isoformat()}"
        stats.segments.append(
            Segment(
                habit.id,
                key,
                quota.version.weight,
                quota.target,
                quota.credit,
                quota.counted,
            )
        )
    stats.open_quotas = [q for q in open_quotas(facts, habit) if q.period.start <= end]
    return stats


def _weighted(habits: dict[int, HabitStats], attr: str) -> float | None:
    num = 0.0
    den = 0.0
    for stats in habits.values():
        total_t = stats.target
        if not total_t:
            continue
        for s in stats.segments:
            w = s.weight * s.target / total_t
            num += w * getattr(s, attr)
            den += w
    return 100.0 * num / den if den else None


def score_window(
    facts: Facts, start: date, end: date, habit_ids: set[int] | None = None
) -> WindowScore:
    """Score ``[start, end]`` for one person. ``habit_ids`` restricts to a subset (visibility)."""
    habits: dict[int, HabitStats] = {}
    open_list: list[QuotaPeriod] = []
    due = resolved = 0
    for habit in facts.habits:
        if habit_ids is not None and habit.id not in habit_ids:
            continue
        stats = _habit_stats(facts, habit, start, end)
        if not stats.segments and not stats.open_quotas and not stats.closed_quotas:
            continue
        habits[habit.id] = stats
        due += stats.due_items
        resolved += stats.resolved_items
        open_list.extend(stats.open_quotas)
    return WindowScore(
        start,
        end,
        facts.today,
        _weighted(habits, "habit_rate"),
        _weighted(habits, "consistency_rate"),
        due,
        resolved,
        habits,
        open_list,
    )


def team_score(a: float | None, b: float | None) -> float | None:
    """Equal influence per person; undefined unless both personal scores exist."""
    if a is None or b is None:
        return None
    return (a + b) / 2.0


def change_pp(current: float | None, previous: float | None) -> float | None:
    """Personal change in percentage points over equivalent windows."""
    if current is None or previous is None:
        return None
    return current - previous


def team_is_final(a: WindowScore, b: WindowScore) -> bool:
    return a.is_final and b.is_final


__all__ = [
    "INCOMPLETE",
    "HabitStats",
    "Segment",
    "WindowScore",
    "change_pp",
    "score_window",
    "team_is_final",
    "team_score",
]
