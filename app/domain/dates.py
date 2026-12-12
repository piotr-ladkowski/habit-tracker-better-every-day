"""Calendar arithmetic. All functions work on local activity dates (``datetime.date``).

UTC timestamps are stored separately; a *local activity date* is what the user meant
("Tuesday") and is kept as written so it never shifts when a timezone setting changes.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo


def local_today(tz_name: str, now: datetime | None = None) -> date:
    """The local calendar date in ``tz_name`` (DST and leap days are handled by zoneinfo)."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(ZoneInfo(tz_name)).date()


def daterange(start: date, end: date) -> Iterator[date]:
    """Inclusive range. Empty when ``end < start``."""
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def week_start_of(d: date, week_start: int = 0) -> date:
    """First day of the week containing ``d``. ``week_start``: 0=Monday ... 6=Sunday."""
    return d - timedelta(days=(d.weekday() - week_start) % 7)


def month_bounds(d: date) -> tuple[date, date]:
    last = calendar.monthrange(d.year, d.month)[1]
    return d.replace(day=1), d.replace(day=last)


def add_months(d: date, months: int) -> date:
    """Calendar month arithmetic that clamps the day (31 Jan + 1 month = 28/29 Feb)."""
    idx = d.year * 12 + (d.month - 1) + months
    y, m = divmod(idx, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


@dataclass(frozen=True)
class Period:
    kind: str  # "week" | "month"
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end

    def iter_days(self) -> Iterator[date]:
        return daterange(self.start, self.end)


def period_containing(kind: str, d: date, week_start: int = 0) -> Period:
    if kind == "week":
        s = week_start_of(d, week_start)
        return Period("week", s, s + timedelta(days=6))
    if kind == "month":
        s, e = month_bounds(d)
        return Period("month", s, e)
    raise ValueError(f"unknown period kind {kind!r}")


def next_period_start(kind: str, d: date, week_start: int = 0) -> date:
    return period_containing(kind, d, week_start).end + timedelta(days=1)


def periods_ending_in(kind: str, start: date, end: date, week_start: int = 0) -> list[Period]:
    """Every period whose *end date* lies in ``[start, end]`` (a closed quota is attributed
    exactly once, by its end date, however a report window cuts through it)."""
    if end < start:
        return []
    out: list[Period] = []
    p = period_containing(kind, start, week_start)
    if p.end < start:  # pragma: no cover - defensive
        p = period_containing(kind, p.end + timedelta(days=1), week_start)
    while p.end <= end:
        if p.end >= start:
            out.append(p)
        p = period_containing(kind, p.end + timedelta(days=1), week_start)
    return out


def previous_equivalent(
    kind: str, start: date, end: date, today: date, week_start: int = 0
) -> tuple[date, date]:
    """The comparable earlier window covering the *same elapsed part* of its period.

    Tuesday of this week compares with Tuesday of last week, never with all of last week.
    ``kind``: week | month | rolling | custom | season.
    """
    elapsed_end = min(end, today)
    elapsed_days = max(0, (elapsed_end - start).days + 1)
    if kind == "week":
        prev_start = start - timedelta(days=7)
        return prev_start, prev_start + timedelta(days=max(elapsed_days, 1) - 1)
    if kind == "month":
        prev_start = add_months(start, -1).replace(day=1)
        _, prev_last = month_bounds(prev_start)
        return prev_start, min(prev_last, prev_start + timedelta(days=max(elapsed_days, 1) - 1))
    length = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    return prev_end - timedelta(days=length - 1), prev_end
