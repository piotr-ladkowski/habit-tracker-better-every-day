"""Supported insights only. Prefer no claim to one built on sparse or incomparable data."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

from app.domain.schedule import FIXED, Facts, day_class
from app.domain.types import FULL, MINIMUM, MISSED
from app.services.loader import Loaded

MIN_PAIRED_DAYS = 20  # check-in associations need at least this many days...
MIN_GROUP_DAYS = 8  # ...and at least this many in each of the two groups
MIN_WEEKS_FOR_TREND = 4


def suggestions_after_misses(habit_name: str, minimum_text: str, misses: int) -> list[str]:
    """Short deterministic advice grounded in real counts (no model involved)."""
    if misses < 3:
        return []
    out = [
        f"„{habit_name}”: {misses} niepowodzenia w ostatnich 14 dniach. To sygnał, żeby plan był łatwiejszy, a nie żebyś się bardziej starał(a)."
    ]
    out.append(
        f"Spróbuj mniejszej wersji{': ' + minimum_text if minimum_text else ''} i zrób ją o tej samej porze."
    )
    out.append("Zmień wyzwalacz (po czym to robisz) albo miejsce, tak by działanie było oczywiste.")
    if misses >= 5:
        out.append(
            "Jeśli to nadal nie działa, zapytaj siebie, czy ten nawyk jest nadal ważny: zmniejsz priorytet albo go zarchiwizuj."
        )
    return out


def recent_misses(facts: Facts, hid: int, info, days: int = 14) -> int:
    n = 0
    for i in range(1, days + 1):
        d = facts.today - timedelta(days=i)
        dv = info.domain.version_at(d)
        if day_class(dv, d) == FIXED and not facts.paused(hid, d):
            st = facts.state_on(hid, d)
            if st is None or st == MISSED:
                n += 1
    return n


@dataclass
class WeekdayRow:
    weekday: int
    due: int
    done: int

    @property
    def rate(self) -> float | None:
        return 100.0 * self.done / self.due if self.due else None


def weekday_profile(loaded: Loaded, start: date, end: date) -> list[WeekdayRow]:
    """Success share per weekday over *scheduled* opportunities only. An unscheduled or paused
    day is never counted, and a flexible habit's unused day is never a failure."""
    rows = [WeekdayRow(i, 0, 0) for i in range(7)]
    facts = loaded.facts
    last = min(end, facts.today - timedelta(days=1))
    for hid, info in loaded.habits.items():
        d = max(start, info.domain.first_day or start)
        while d <= last:
            dv = info.domain.version_at(d)
            if day_class(dv, d) == FIXED and not facts.paused(hid, d):
                st = facts.state_on(hid, d)
                if st is not None:  # only recorded days: unknowns are not guessed
                    rows[d.weekday()].due += 1
                    rows[d.weekday()].done += 1 if st in (FULL, MINIMUM) else 0
            d += timedelta(days=1)
    return rows


def weekend_trend(series_scores: list[tuple[date, float | None]]) -> str | None:
    """Placeholder for weekend-specific claims: made only from four comparable weeks."""
    return None


@dataclass
class Association:
    habit_name: str
    metric: str
    n_done: int
    n_other: int
    mean_done: float
    mean_other: float
    ci: float

    @property
    def diff(self) -> float:
        return self.mean_done - self.mean_other


def checkin_associations(
    loaded: Loaded, checkins: dict[date, tuple[int | None, int | None]]
) -> list[Association]:
    """Exploratory, private: mood/energy on days a habit was done vs not done.

    Shown only above documented sample thresholds with counts and a 95% interval; the wording
    in the UI makes no causal claim."""
    out: list[Association] = []
    facts = loaded.facts
    for hid, info in loaded.habits.items():
        for idx, metric in ((0, "energia"), (1, "nastrój")):
            done, other = [], []
            for d, vals in checkins.items():
                v = vals[idx]
                if v is None or d >= facts.today:
                    continue
                dv = info.domain.version_at(d)
                if day_class(dv, d) != FIXED or facts.paused(hid, d):
                    continue
                st = facts.state_on(hid, d)
                if st is None:
                    continue
                (done if st in (FULL, MINIMUM) else other).append(v)
            if (
                len(done) + len(other) < MIN_PAIRED_DAYS
                or min(len(done), len(other)) < MIN_GROUP_DAYS
            ):
                continue
            md, mo = sum(done) / len(done), sum(other) / len(other)
            vd = sum((x - md) ** 2 for x in done) / (len(done) - 1)
            vo = sum((x - mo) ** 2 for x in other) / (len(other) - 1)
            ci = 1.96 * math.sqrt(vd / len(done) + vo / len(other))
            out.append(Association(info.latest().name, metric, len(done), len(other), md, mo, ci))
    return out
