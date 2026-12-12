"""Achievement criteria: pure, deterministic and modest (no points, XP or levels).

Every award has a stable ``occurrence_key``. Re-evaluating after a correction yields the same
keys for facts that still hold, so persisting is idempotent, and keys that no longer hold
can be invalidated. A broken streak never removes an award for a run that really happened.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.domain import streaks
from app.domain.dates import Period
from app.domain.schedule import Facts
from app.domain.scoring import WindowScore, score_window
from app.domain.types import FULL, MINIMUM

POWER_DUO_THRESHOLD = 85.0
ON_FIRE_LENGTH = 7
FOUNDATION_REPS = 30
LEVEL_UP_MIN_HISTORY = 4
LOCKED_IN_WEEKS = 4
CONSISTENCY_MASTER_WEEKS = 6
CONSISTENCY_MASTER_THRESHOLD = 90.0
SEASON_MIN_COMPLETENESS = 0.8
SEASON_MIN_WEEKS = 6

CATALOG: dict[str, dict] = {
    "first_step": dict(
        name="Pierwszy krok",
        scope="habit",
        repeat=False,
        text="Pierwsze zaliczenie nawyku (pełne lub minimum).",
    ),
    "on_fire": dict(
        name="W rytmie",
        scope="habit",
        repeat=True,
        text="Siedem kolejnych udanych powtórzeń. Każda osobna seria liczy się raz.",
    ),
    "comeback": dict(
        name="Powrót",
        scope="habit",
        repeat=True,
        text="Udane następne powtórzenie po potwierdzonym pominięciu.",
    ),
    "foundation": dict(
        name="Fundament",
        scope="habit",
        repeat=False,
        text="30 zaliczonych powtórzeń jednego nawyku.",
    ),
    "level_up": dict(
        name="Nowy poziom",
        scope="user",
        repeat=True,
        text="Rekordowy, sfinalizowany tydzień Habit Score (po co najmniej 4 wcześniejszych).",
    ),
    "power_duo": dict(
        name="Duet",
        scope="team",
        repeat=True,
        text=f"Oboje macie w sfinalizowanym tygodniu Habit Score co najmniej {POWER_DUO_THRESHOLD:.0f}%.",
    ),
    "locked_in": dict(
        name="Pewniak",
        scope="habit",
        repeat=False,
        text=f"Fundamentalny nawyk (priorytet 5) wykonany w pełni przez {LOCKED_IN_WEEKS} kolejne tygodnie.",
    ),
    "milestone": dict(
        name="Kamień milowy", scope="user", repeat=True, text="Ukończony kamień milowy celu."
    ),
    "consistency_master": dict(
        name="Mistrz regularności",
        scope="user",
        repeat=True,
        text=f"{CONSISTENCY_MASTER_WEEKS} kolejnych sfinalizowanych tygodni z Consistency Score co najmniej {CONSISTENCY_MASTER_THRESHOLD:.0f}%.",
    ),
    "season_complete": dict(
        name="Sezon ukończony",
        scope="user",
        repeat=True,
        text="Ukończony sezon z wystarczającą kompletnością danych (co najmniej 80%).",
    ),
}


@dataclass(frozen=True)
class Award:
    key: str  # unique occurrence key
    achievement_id: str
    scope: str  # habit | user | team
    unlocked_on: date
    user_id: int | None = None
    habit_id: int | None = None
    detail: dict = field(default_factory=dict, compare=False, hash=False)


def user_awards(
    user_id: int,
    facts: Facts,
    weeks: list[tuple[Period, WindowScore]],
    heavy_habits: dict[int, list[tuple[Period, WindowScore]]],
    milestones: list[tuple[int, int, date]],
    seasons: list[tuple[int, date, date, WindowScore]],
) -> dict[str, Award]:
    out: dict[str, Award] = {}

    def add(a: Award) -> None:
        out[a.key] = a

    # --- per-habit
    for habit in facts.habits:
        hid = habit.id
        occs = streaks.occurrences(facts, habit)
        successes = [o for o in occs if o.outcome == streaks.SUCCESS]
        if successes:
            add(Award(f"first_step:h{hid}", "first_step", "habit", successes[0].end, user_id, hid))
        # on_fire: date of the 7th success of each maximal run
        run: list[streaks.Occurrence] = []
        for o in occs + [streaks.Occurrence(date.max, streaks.MISS, "day")]:
            if o.outcome == streaks.SUCCESS:
                run.append(o)
            elif o.outcome == streaks.PENDING:
                continue
            else:
                if len(run) >= ON_FIRE_LENGTH:
                    add(
                        Award(
                            f"on_fire:h{hid}:{run[0].end.isoformat()}",
                            "on_fire",
                            "habit",
                            run[ON_FIRE_LENGTH - 1].end,
                            user_id,
                            hid,
                            {"length": len(run)},
                        )
                    )
                run = []
        for miss_end, ret in _comebacks(occs):
            add(
                Award(
                    f"comeback:h{hid}:{miss_end.isoformat()}",
                    "comeback",
                    "habit",
                    ret,
                    user_id,
                    hid,
                )
            )
        reps = sorted(
            d for d, st in facts.entry_index.get(hid, {}).items() if st in (FULL, MINIMUM)
        )
        if len(reps) >= FOUNDATION_REPS:
            add(
                Award(
                    f"foundation:h{hid}",
                    "foundation",
                    "habit",
                    reps[FOUNDATION_REPS - 1],
                    user_id,
                    hid,
                )
            )

    # --- locked in: weight-5 habits, N consecutive finalised weeks at habit rate 100%
    for hid, series in heavy_habits.items():
        streak = 0
        for period, ws in series:
            st = ws.habits.get(hid)
            ok = (
                ws.is_final
                and st is not None
                and st.target >= 3
                and (st.habit_rate or 0) >= 1.0 - 1e-9
            )
            streak = streak + 1 if ok else 0
            if streak == LOCKED_IN_WEEKS:
                add(Award(f"locked_in:h{hid}", "locked_in", "habit", period.end, user_id, hid))
                break

    # --- weekly user awards
    best = None
    seen_final = 0
    for period, ws in weeks:
        if ws.is_final and ws.habit_score is not None:
            if (
                best is not None
                and seen_final >= LEVEL_UP_MIN_HISTORY
                and ws.habit_score > best + 1e-9
            ):
                add(
                    Award(
                        f"level_up:u{user_id}:{period.start.isoformat()}",
                        "level_up",
                        "user",
                        period.end,
                        user_id,
                        None,
                        {"score": ws.habit_score},
                    )
                )
            best = ws.habit_score if best is None else max(best, ws.habit_score)
            seen_final += 1
    run_weeks: list[Period] = []
    for period, ws in weeks:
        ok = (
            ws.is_final
            and ws.consistency_score is not None
            and ws.consistency_score >= CONSISTENCY_MASTER_THRESHOLD
        )
        if ok:
            run_weeks.append(period)
            if len(run_weeks) == CONSISTENCY_MASTER_WEEKS:
                add(
                    Award(
                        f"consistency_master:u{user_id}:{run_weeks[0].start.isoformat()}",
                        "consistency_master",
                        "user",
                        period.end,
                        user_id,
                    )
                )
                run_weeks = []  # non-overlapping blocks
        else:
            run_weeks = []

    for goal_id, ms_id, done_on in milestones:
        add(
            Award(
                f"milestone:g{goal_id}:m{ms_id}",
                "milestone",
                "user",
                done_on,
                user_id,
                None,
                {"goal_id": goal_id},
            )
        )
    for season_id, start, end, sc in seasons:
        complete = sc.completeness is not None and sc.completeness >= SEASON_MIN_COMPLETENESS
        enough = (end - start).days + 1 >= SEASON_MIN_WEEKS * 7
        if complete and enough and sc.is_final:
            add(
                Award(
                    f"season_complete:u{user_id}:s{season_id}",
                    "season_complete",
                    "user",
                    end,
                    user_id,
                )
            )
    return out


def _comebacks(occs: list[streaks.Occurrence]) -> list[tuple[date, date]]:
    out = []
    for i, o in enumerate(occs):
        if (
            o.outcome == streaks.MISS
            and i + 1 < len(occs)
            and occs[i + 1].outcome == streaks.SUCCESS
        ):
            out.append((o.end, occs[i + 1].end))
    return out


def team_awards(
    a_weeks: list[tuple[Period, WindowScore]], b_weeks: list[tuple[Period, WindowScore]]
) -> dict[str, Award]:
    out: dict[str, Award] = {}
    b_by_start = {p.start: s for p, s in b_weeks}
    for period, sa in a_weeks:
        sb = b_by_start.get(period.start)
        if sb is None or not (sa.is_final and sb.is_final):
            continue
        if (
            sa.habit_score is not None
            and sb.habit_score is not None
            and sa.habit_score >= POWER_DUO_THRESHOLD
            and sb.habit_score >= POWER_DUO_THRESHOLD
        ):
            out[f"power_duo:{period.start.isoformat()}"] = Award(
                f"power_duo:{period.start.isoformat()}", "power_duo", "team", period.end
            )
    return out


def weekly_scores(facts: Facts, first: date, habit_ids: set[int] | None = None):
    """Closed weeks from ``first`` up to (excluding) the current week."""
    from app.domain.dates import period_containing

    cur = period_containing("week", facts.today, facts.week_start)
    p = period_containing("week", first, facts.week_start)
    out = []
    while p.end < cur.start:
        out.append((p, score_window(facts, p.start, p.end, habit_ids)))
        p = Period("week", p.start + timedelta(days=7), p.end + timedelta(days=7))
    return out
