"""Calendar cells derived from facts: recorded states and derived display states."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.domain.dates import daterange
from app.domain.schedule import FIXED, Facts, day_class
from app.domain.types import FULL, MINIMUM, MISSED
from app.services.loader import HabitInfo, Loaded

SYMBOL = {
    FULL: ("✓", "Wykonane"),
    MINIMUM: ("◐", "Minimum"),
    MISSED: ("✕", "Pominięte"),
    "unlogged": ("○", "Niezapisane"),
    "paused": ("‖", "Pauza"),
    "none": ("·", "Nie dotyczy"),
    "future": ("–", "Przyszłość"),
}


@dataclass
class Cell:
    day: date
    kind: str  # one of SYMBOL keys
    in_month: bool = True

    @property
    def symbol(self) -> str:
        return SYMBOL[self.kind][0]

    @property
    def label(self) -> str:
        return SYMBOL[self.kind][1]


def habit_cell(facts: Facts, info: HabitInfo, d: date) -> str:
    """Display state of one habit on one day (derived; nothing is stored for empty days)."""
    if d > facts.today:
        return "future"
    st = facts.state_on(info.id, d)
    cls = day_class(info.domain.version_at(d), d)
    if st in (FULL, MINIMUM, MISSED):
        return st
    if cls is None:
        return "none"
    if facts.paused(info.id, d):
        return "paused"
    if cls == FIXED:
        return "unlogged"
    return "none"  # a flexible habit's unused day is never a failure


@dataclass
class DayTotal:
    day: date
    due: int
    done: int
    minimum: int
    missed: int
    unlogged: int
    extra: int  # recorded repetitions on flexible habits
    in_month: bool = True

    @property
    def status(self) -> str:
        if self.due == 0 and not self.extra:
            return "none"
        if self.due == 0:
            return FULL
        if self.unlogged and self.done == 0 and self.missed == 0:
            return "unlogged"
        if self.done == self.due and self.minimum == 0:
            return FULL
        if self.done == self.due:
            return MINIMUM
        return "partial"


def day_totals(
    loaded: Loaded, start: date, end: date, month: int | None = None
) -> dict[date, DayTotal]:
    facts = loaded.facts
    out: dict[date, DayTotal] = {}
    for d in daterange(start, end):
        t = DayTotal(d, 0, 0, 0, 0, 0, 0, month is None or d.month == month)
        if d <= facts.today:
            for hid, info in loaded.habits.items():
                v = info.domain.version_at(d)
                cls = day_class(v, d)
                st = facts.state_on(hid, d)
                if cls == FIXED and not facts.paused(hid, d):
                    t.due += 1
                    if st in (FULL, MINIMUM):
                        t.done += 1
                        t.minimum += 1 if st == MINIMUM else 0
                    elif st == MISSED:
                        t.missed += 1
                    else:
                        t.unlogged += 1
                elif st in (FULL, MINIMUM):
                    t.extra += 1
        out[d] = t
    return out


def month_grid(d: date, week_start: int = 0) -> tuple[date, date]:
    first = d.replace(day=1)
    start = first - timedelta(days=(first.weekday() - week_start) % 7)
    nxt = (first + timedelta(days=32)).replace(day=1)
    last = nxt - timedelta(days=1)
    end = last + timedelta(days=(week_start + 6 - last.weekday()) % 7)
    return start, end
