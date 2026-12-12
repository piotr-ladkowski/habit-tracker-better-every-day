"""Plain data carried into the scoring and streak modules."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date

FULL = "full"
MINIMUM = "minimum"
MISSED = "missed"
ENTRY_STATES = (FULL, MINIMUM, MISSED)

DAILY = "daily"
WEEKDAYS = "weekdays"
WEEKLY = "weekly"
MONTHLY = "monthly"
SCHEDULES = (DAILY, WEEKDAYS, WEEKLY, MONTHLY)
FIXED_SCHEDULES = (DAILY, WEEKDAYS)
FLEX_KIND = {WEEKLY: "week", MONTHLY: "month"}

DEFAULT_MIN_CREDIT = 0.5


@dataclass(frozen=True)
class HabitVersion:
    """One immutable, effective-dated snapshot of the rules for a habit."""

    id: int
    habit_id: int
    effective_from: date
    weight: int
    schedule: str
    weekdays: frozenset[int] = frozenset()
    target_n: int = 1
    min_credit: float = DEFAULT_MIN_CREDIT
    active: bool = True


@dataclass
class Habit:
    id: int
    owner_id: int
    versions: list[HabitVersion] = field(default_factory=list)
    _keys: list[tuple[date, int]] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self.versions.sort(key=lambda v: (v.effective_from, v.id))
        self._keys = [(v.effective_from, v.id) for v in self.versions]

    def version_at(self, d: date) -> HabitVersion | None:
        """Latest version whose effective date is <= d (later id wins on equal dates)."""
        i = bisect_right(self._keys, (d, 1 << 62)) - 1
        return self.versions[i] if i >= 0 else None

    @property
    def first_day(self) -> date | None:
        return self.versions[0].effective_from if self.versions else None


@dataclass(frozen=True)
class Entry:
    habit_id: int
    local_date: date
    state: str


@dataclass(frozen=True)
class Pause:
    start: date
    end: date
    habit_id: int | None = None  # None = all of the user's habits


@dataclass(frozen=True)
class Confirmation:
    """Owner confirmed that a closed quota period had no further repetitions (even zero)."""

    habit_id: int
    period_start: date
