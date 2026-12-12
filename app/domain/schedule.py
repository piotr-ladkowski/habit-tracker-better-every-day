"""Which days count for a habit, and what a flexible quota asks for.

Every calendar day is classified by the habit version in effect *that day*:

* ``fixed``  - a daily/weekday habit scheduled for that weekday (a due opportunity)
* ``weekly`` / ``monthly`` - a flexible habit; the day is eligible for its period quota
* ``None``   - not applicable (before activation, after deactivation, unscheduled weekday)

Because each day belongs to exactly one regime, switching schedule types can never count a
day (or a target) twice. Edits to flexible rules are applied from the next quota boundary
by the service layer; this module also copes with misaligned data through eligible days.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app.domain.dates import Period, daterange, period_containing, periods_ending_in
from app.domain.types import (
    DAILY,
    FIXED_SCHEDULES,
    FLEX_KIND,
    FULL,
    MINIMUM,
    WEEKDAYS,
    Confirmation,
    Entry,
    Habit,
    HabitVersion,
    Pause,
)

FIXED = "fixed"


def day_class(v: HabitVersion | None, d: date) -> str | None:
    if v is None or not v.active:
        return None
    if v.schedule == DAILY:
        return FIXED
    if v.schedule == WEEKDAYS:
        return FIXED if d.weekday() in v.weekdays else None
    return v.schedule  # weekly | monthly


@dataclass
class Facts:
    """Everything the scoring functions need for one person, already loaded from storage."""

    habits: list[Habit]
    entries: list[Entry] = field(default_factory=list)
    pauses: list[Pause] = field(default_factory=list)
    confirmations: list[Confirmation] = field(default_factory=list)
    today: date = field(default_factory=date.today)
    week_start: int = 0

    def __post_init__(self) -> None:
        self.by_habit: dict[int, Habit] = {h.id: h for h in self.habits}
        self.entry_index: dict[int, dict[date, str]] = {}
        for e in self.entries:
            self.entry_index.setdefault(e.habit_id, {})[e.local_date] = e.state
        self._confirmed = {(c.habit_id, c.period_start) for c in self.confirmations}
        self._pauses_by_habit: dict[int | None, list[Pause]] = {}
        for p in self.pauses:
            self._pauses_by_habit.setdefault(p.habit_id, []).append(p)

    def state_on(self, habit_id: int, d: date) -> str | None:
        return self.entry_index.get(habit_id, {}).get(d)

    def paused(self, habit_id: int, d: date) -> bool:
        for key in (None, habit_id):
            for p in self._pauses_by_habit.get(key, ()):
                if p.start <= d <= p.end:
                    return True
        return False

    def confirmed(self, habit_id: int, period_start: date) -> bool:
        return (habit_id, period_start) in self._confirmed


@dataclass(frozen=True)
class Opportunity:
    habit_id: int
    day: date
    version: HabitVersion


def fixed_opportunities(facts: Facts, habit: Habit, start: date, end: date) -> list[Opportunity]:
    """Due fixed opportunities in [start, min(end, today)]: active, scheduled, unpaused."""
    last = min(end, facts.today)
    out = []
    for d in daterange(max(start, habit.first_day or start), last):
        v = habit.version_at(d)
        if day_class(v, d) == FIXED and not facts.paused(habit.id, d):
            out.append(Opportunity(habit.id, d, v))
    return out


OPEN = "open"
MET = "met"
CONFIRMED_SHORT = "confirmed_short"
INCOMPLETE = "incomplete"
NO_TARGET = "no_target"


@dataclass(frozen=True)
class QuotaPeriod:
    habit_id: int
    period: Period
    version: HabitVersion  # governing version (first applicable day of the period)
    eligible_days: int
    target: int  # T for this period (0 = no target)
    full: int  # qualifying Full entries counted toward the target
    minimum: int  # qualifying Minimum entries counted toward the target
    recorded: int  # all qualifying repetitions, extras included
    credit: float  # E: highest-credit entries up to the target
    status: str

    @property
    def counted(self) -> int:
        return self.full + self.minimum

    @property
    def extras(self) -> int:
        return max(0, self.recorded - self.counted)

    @property
    def remaining(self) -> int:
        return max(0, self.target - self.counted)

    @property
    def closed(self) -> bool:
        return self.status != OPEN

    @property
    def resolved(self) -> bool:
        return self.status in (MET, CONFIRMED_SHORT, NO_TARGET)


def flexible_target(n: int, eligible: int, days_in_period: int) -> int:
    """``min(eligible, ceil(N * eligible / days_in_period))``; zero eligible days: no target."""
    if eligible <= 0 or n <= 0:
        return 0
    return min(eligible, -(-n * eligible // days_in_period))


def quota_for_period(
    facts: Facts, habit: Habit, period: Period, schedule: str
) -> QuotaPeriod | None:
    """The quota of one period, or None when the habit is not on ``schedule`` that period."""
    class_days = [d for d in period.iter_days() if day_class(habit.version_at(d), d) == schedule]
    if not class_days:
        return None
    gov = habit.version_at(class_days[0])
    assert gov is not None
    eligible = [d for d in class_days if not facts.paused(habit.id, d)]
    target = flexible_target(gov.target_n, len(eligible), period.days)

    states = facts.entry_index.get(habit.id, {})
    qualifying = [(d, states[d]) for d in class_days if states.get(d) in (FULL, MINIMUM)]
    # highest credit first (Full before Minimum), earliest date breaks ties deterministically
    qualifying.sort(key=lambda x: (0 if x[1] == FULL else 1, x[0]))
    counted = qualifying[:target]
    full = sum(1 for _, s in counted if s == FULL)
    minimum = len(counted) - full
    credit = full + minimum * gov.min_credit

    if target == 0:
        status = NO_TARGET
    elif period.end >= facts.today:
        status = OPEN
    elif len(counted) >= target:
        status = MET
    elif facts.confirmed(habit.id, period.start):
        status = CONFIRMED_SHORT
    else:
        status = INCOMPLETE
    # A period containing today stays OPEN even when its target is already met: it can still
    # change, so it is shown as progress and never scored until it has ended.
    return QuotaPeriod(
        habit.id, period, gov, len(eligible), target, full, minimum, len(qualifying), credit, status
    )


def quota_periods_ending_in(
    facts: Facts, habit: Habit, start: date, end: date
) -> list[QuotaPeriod]:
    """Closed-or-open quotas whose period *ends* in [start, end], for every flexible schedule."""
    out: list[QuotaPeriod] = []
    for schedule, kind in FLEX_KIND.items():
        for period in periods_ending_in(kind, start, end, facts.week_start):
            q = quota_for_period(facts, habit, period, schedule)
            if q is not None:
                out.append(q)
    out.sort(key=lambda q: q.period.end)
    return out


def open_quotas(facts: Facts, habit: Habit) -> list[QuotaPeriod]:
    """Quotas that still accept repetitions (period containing today)."""
    out: list[QuotaPeriod] = []
    for schedule, kind in FLEX_KIND.items():
        q = quota_for_period(
            facts, habit, period_containing(kind, facts.today, facts.week_start), schedule
        )
        if q is not None and q.target > 0:
            out.append(q)
    return out


def is_fixed(v: HabitVersion | None) -> bool:
    return v is not None and v.schedule in FIXED_SCHEDULES
