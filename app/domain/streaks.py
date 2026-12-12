"""Streaks, comebacks and recovery rates, derived from the same facts as scores.

An *occurrence* is one thing a habit asked for: a due fixed day, or one closed quota period.
Outcomes: ``success`` (Minimum or better / quota met), ``miss`` (explicit Missed / confirmed
shortfall), ``unlogged`` (no evidence yet) and ``pending`` (today, still possible).
Pauses and unscheduled days are not occurrences, so they neither break nor extend streaks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.domain.schedule import (
    CONFIRMED_SHORT,
    MET,
    Facts,
    fixed_opportunities,
    quota_periods_ending_in,
)
from app.domain.types import FULL, MINIMUM, MISSED, Habit

SUCCESS = "success"
MISS = "miss"
UNLOGGED = "unlogged"
PENDING = "pending"


@dataclass(frozen=True)
class Occurrence:
    end: date  # the day it is decided (a fixed day, or the period end)
    outcome: str
    unit: str  # "day" | "week" | "month"
    start: date | None = None


def occurrences(facts: Facts, habit: Habit) -> list[Occurrence]:
    first = habit.first_day
    if first is None or first > facts.today:
        return []
    out: list[Occurrence] = []
    for opp in fixed_opportunities(facts, habit, first, facts.today):
        state = facts.state_on(habit.id, opp.day)
        if state in (FULL, MINIMUM):
            outcome = SUCCESS
        elif state == MISSED:
            outcome = MISS
        elif opp.day == facts.today:
            outcome = PENDING
        else:
            outcome = UNLOGGED
        out.append(Occurrence(opp.day, outcome, "day", opp.day))
    for q in quota_periods_ending_in(facts, habit, first, facts.today):
        if q.target == 0 or q.status == "open":
            continue
        outcome = SUCCESS if q.status == MET else MISS if q.status == CONFIRMED_SHORT else UNLOGGED
        out.append(Occurrence(q.period.end, outcome, q.period.kind, q.period.start))
    out.sort(key=lambda o: o.end)
    return out


@dataclass(frozen=True)
class StreakStats:
    current: int
    longest: int
    unit: str | None
    successes: int  # successful occurrences (days or periods)
    comebacks: int
    evaluable_misses: int

    @property
    def comeback_rate(self) -> float | None:
        return 100.0 * self.comebacks / self.evaluable_misses if self.evaluable_misses else None


def streak_stats(occs: list[Occurrence]) -> StreakStats:
    longest = run = 0
    for o in occs:
        if o.outcome == SUCCESS:
            run += 1
            longest = max(longest, run)
        elif o.outcome == PENDING:
            continue  # today is not over: neither breaks nor extends
        else:
            run = 0
    comebacks, evaluable = comeback_counts(occs)
    unit = occs[-1].unit if occs else None
    return StreakStats(
        run, longest, unit, sum(1 for o in occs if o.outcome == SUCCESS), comebacks, evaluable
    )


def comeback_counts(occs: list[Occurrence]) -> tuple[int, int]:
    """(successful returns, evaluable confirmed misses).

    For each confirmed miss the *next* occurrence decides it. Pending or unknown outcomes are
    excluded; we never jump over an unknown to find a later success.
    """
    ok = total = 0
    for i, o in enumerate(occs):
        if o.outcome != MISS or i + 1 >= len(occs):
            continue
        nxt = occs[i + 1].outcome
        if nxt == SUCCESS:
            ok += 1
            total += 1
        elif nxt == MISS:
            total += 1
    return ok, total


def comeback_dates(occs: list[Occurrence]) -> list[date]:
    """Miss dates that were followed by an immediate return (for one-time-per-event awards)."""
    return [
        o.end
        for i, o in enumerate(occs)
        if o.outcome == MISS and i + 1 < len(occs) and occs[i + 1].outcome == SUCCESS
    ]


def success_runs(occs: list[Occurrence], min_len: int) -> list[tuple[date, int]]:
    """(start date of the run, length) for every maximal success run of at least min_len."""
    runs: list[tuple[date, int]] = []
    run = 0
    start: date | None = None
    for o in occs:
        if o.outcome == SUCCESS:
            if run == 0:
                start = o.end
            run += 1
        elif o.outcome == PENDING:
            continue
        else:
            if run >= min_len and start:
                runs.append((start, run))
            run = 0
    if run >= min_len and start:
        runs.append((start, run))
    return runs


def rolling_consistency(facts: Facts, habit: Habit, days: int) -> float | None:
    """Share of the last ``days`` due fixed opportunities done at Minimum or better.

    Only meaningful for fixed schedules; flexible habits use their quota periods instead.
    """
    from datetime import timedelta

    opps = fixed_opportunities(facts, habit, facts.today - timedelta(days=days - 1), facts.today)
    if not opps:
        return None
    done = sum(1 for o in opps if facts.state_on(habit.id, o.day) in (FULL, MINIMUM))
    return 100.0 * done / len(opps)
