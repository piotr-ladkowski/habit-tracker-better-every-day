"""Windows, comparisons and series shared by Dashboard, Calendar, Analytics and challenges."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.domain import streaks
from app.domain.dates import (
    Period,
    add_months,
    month_bounds,
    period_containing,
    previous_equivalent,
    week_start_of,
)
from app.domain.schedule import Facts
from app.domain.scoring import WindowScore, change_pp, score_window, team_score
from app.services.errors import ServiceError
from app.services.loader import Loaded

WINDOW_KEYS = ["week", "prev_week", "month", "30d", "season", "custom"]
WINDOW_LABELS = {
    "week": "Ten tydzień",
    "prev_week": "Poprzedni tydzień",
    "month": "Ten miesiąc",
    "30d": "Ostatnie 30 dni",
    "season": "Sezon",
    "custom": "Zakres",
}
MAX_CUSTOM_DAYS = 800
LOOKBACK_FOR_QUOTAS = 35  # a closed monthly quota can start ~31 days before a window


@dataclass(frozen=True)
class Window:
    key: str
    start: date
    end: date
    kind: str  # for the comparable earlier window: week | month | rolling | season | custom

    @property
    def label(self) -> str:
        return WINDOW_LABELS.get(self.key, "Zakres")


def resolve_window(
    key: str,
    today: date,
    week_start: int = 0,
    custom: tuple[date, date] | None = None,
    season: tuple[date, date] | None = None,
) -> Window:
    if key == "week":
        p = period_containing("week", today, week_start)
        return Window(key, p.start, p.end, "week")
    if key == "prev_week":
        p = period_containing("week", today - timedelta(days=7), week_start)
        return Window(key, p.start, p.end, "week")
    if key == "month":
        a, b = month_bounds(today)
        return Window(key, a, b, "month")
    if key == "30d":
        return Window(key, today - timedelta(days=29), today, "rolling")
    if key == "season":
        if season is None:
            raise ServiceError("Nie ma aktywnego sezonu.")
        return Window(key, season[0], season[1], "season")
    if key == "custom":
        if custom is None:
            raise ServiceError("Podaj zakres dat.")
        a, b = custom
        if b < a:
            raise ServiceError("Koniec zakresu nie może być przed początkiem.")
        if (b - a).days + 1 > MAX_CUSTOM_DAYS:
            raise ServiceError(f"Zakres może mieć najwyżej {MAX_CUSTOM_DAYS} dni.")
        return Window(key, a, b, "custom")
    raise ServiceError("Nieznany zakres.")


def window_since(win: Window) -> date:
    """Earliest entry date needed to score the window and its comparable predecessor."""
    return win.start - timedelta(days=LOOKBACK_FOR_QUOTAS + max(60, (win.end - win.start).days + 1))


def comparable(win: Window, today: date, week_start: int = 0) -> tuple[date, date] | None:
    if win.key == "season":
        return None
    return previous_equivalent(win.kind, win.start, win.end, today, week_start)


@dataclass
class PersonResult:
    score: WindowScore
    prev: WindowScore | None
    habit_change: float | None
    consistency_change: float | None


def person_result(
    facts: Facts, win: Window, week_start: int, habit_ids: set[int] | None = None
) -> PersonResult:
    score = score_window(facts, win.start, win.end, habit_ids)
    cmp_ = comparable(win, facts.today, week_start)
    prev = score_window(facts, cmp_[0], cmp_[1], habit_ids) if cmp_ else None
    return PersonResult(
        score,
        prev,
        change_pp(score.habit_score, prev.habit_score) if prev else None,
        change_pp(score.consistency_score, prev.consistency_score) if prev else None,
    )


@dataclass
class WeekPoint:
    period: Period
    score: WindowScore

    @property
    def label(self) -> str:
        return self.period.start.strftime("%d.%m")


def weekly_series(
    facts: Facts, weeks: int, week_start: int = 0, habit_ids: set[int] | None = None
) -> list[WeekPoint]:
    """The last ``weeks`` calendar weeks (the current one is partial and not final)."""
    cur = period_containing("week", facts.today, week_start)
    out = []
    for i in range(weeks - 1, -1, -1):
        s = cur.start - timedelta(weeks=i)
        p = Period("week", s, s + timedelta(days=6))
        out.append(WeekPoint(p, score_window(facts, p.start, p.end, habit_ids)))
    return out


def monthly_series(facts: Facts, months: int, habit_ids: set[int] | None = None):
    out = []
    first = facts.today.replace(day=1)
    for i in range(months - 1, -1, -1):
        a = add_months(first, -i).replace(day=1)
        _, b = month_bounds(a)
        out.append((a, b, score_window(facts, a, b, habit_ids)))
    return out


def rolling_average(values: list[float | None], n: int = 4) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(values)):
        chunk = [v for v in values[max(0, i - n + 1) : i + 1] if v is not None]
        out.append(sum(chunk) / len(chunk) if len(chunk) >= 2 else None)
    return out


@dataclass
class Records:
    best_week: WeekPoint | None
    longest_streak: tuple[str, int, str] | None  # (habit name, length, unit)


def records(loaded: Loaded, series: list[WeekPoint]) -> Records:
    """Records only count finalised evidence: unknowns never create a record."""
    finals = [p for p in series if p.score.is_final and p.score.habit_score is not None]
    best = max(finals, key=lambda p: p.score.habit_score, default=None)
    top: tuple[str, int, str] | None = None
    for info in loaded.habits.values():
        st = streaks.streak_stats(streaks.occurrences(loaded.facts, info.domain))
        if st.longest and (top is None or st.longest > top[1]):
            top = (info.latest().name, st.longest, st.unit or "day")
    return Records(best, top)


def week_start_for(user_week_start: int, d: date) -> date:
    return week_start_of(d, user_week_start)


__all__ = [
    "Loaded",
    "Records",
    "Window",
    "WINDOW_KEYS",
    "WINDOW_LABELS",
    "comparable",
    "monthly_series",
    "person_result",
    "records",
    "resolve_window",
    "rolling_average",
    "team_score",
    "weekly_series",
    "window_since",
]
