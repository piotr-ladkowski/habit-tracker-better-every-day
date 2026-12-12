from datetime import date, timedelta

import pytest
from app.domain import streaks
from app.domain.goals import (
    goal_progress,
    goal_score,
    milestone_progress,
    numeric_progress,
)
from app.domain.types import FULL, MINIMUM, MISSED, WEEKLY, Confirmation, Pause

from tests.helpers import entries, facts, habit, version

D0 = date(2025, 3, 3)


def occs(states, today=None, **kw):
    n = len(states)
    f = facts([habit(**kw)], entries(1, D0, states), today=today or D0 + timedelta(days=n))
    return streaks.occurrences(f, f.habits[0]), f


def test_streak_counts_minimum_or_better_and_breaks_on_miss():
    o, _ = occs([FULL, MINIMUM, FULL, MISSED, FULL, FULL])
    st = streaks.streak_stats(o)
    assert (st.current, st.longest) == (2, 3)


def test_unlogged_gap_cannot_extend_and_is_not_a_confirmed_miss():
    o, _ = occs([FULL, FULL, None, FULL, FULL])
    st = streaks.streak_stats(o)
    assert (st.current, st.longest) == (2, 2)
    assert st.evaluable_misses == 0 and st.comeback_rate is None


def test_today_unlogged_is_pending_and_does_not_break_the_streak():
    f = facts([habit()], entries(1, D0, [FULL, FULL, FULL]), today=D0 + timedelta(days=3))
    st = streaks.streak_stats(streaks.occurrences(f, f.habits[0]))
    assert st.current == 3


def test_pauses_and_unscheduled_days_neither_break_nor_extend():
    h = habit(1, [version(1, schedule="weekdays", weekdays=(0, 1, 2, 3, 4))])
    ents = entries(1, D0, [FULL] * 5) + entries(
        1, D0 + timedelta(days=7), [FULL] * 5
    )  # two work weeks
    f = facts([h], ents, today=D0 + timedelta(days=14))
    assert streaks.streak_stats(streaks.occurrences(f, h)).current == 10
    pauses = [Pause(D0 + timedelta(days=2), D0 + timedelta(days=3))]
    f = facts(
        [h],
        entries(1, D0, [FULL, FULL]) + entries(1, D0 + timedelta(days=4), [FULL]),
        today=D0 + timedelta(days=5),
        pauses=pauses,
    )
    assert streaks.streak_stats(streaks.occurrences(f, h)).current == 3


def test_comeback_rate_evaluates_the_next_occurrence_only():
    o, _ = occs([FULL, MISSED, FULL, MISSED, MISSED, FULL])
    ok, total = streaks.comeback_counts(o)
    assert (ok, total) == (2, 3)  # miss->success, miss->miss(fail), miss->success
    st = streaks.streak_stats(o)
    assert st.comeback_rate == pytest.approx(100 * 2 / 3)


def test_comeback_never_jumps_over_an_unknown():
    o, _ = occs([FULL, MISSED, None, FULL])
    assert streaks.comeback_counts(o) == (0, 0)  # the miss's next outcome is unknown -> excluded


def test_miss_followed_by_pending_today_is_excluded():
    f = facts([habit()], entries(1, D0, [FULL, MISSED]), today=D0 + timedelta(days=2))
    assert streaks.comeback_counts(streaks.occurrences(f, f.habits[0])) == (0, 0)


def test_empty_comeback_is_na():
    assert streaks.streak_stats([]).comeback_rate is None


def test_flexible_streak_uses_closed_periods_meeting_target():
    h = habit(1, [version(1, frm=D0, schedule=WEEKLY, n=2)])
    ents = (
        entries(1, D0, [FULL, None, FULL])
        + entries(1, D0 + timedelta(days=7), [FULL, FULL])
        + entries(1, D0 + timedelta(days=14), [FULL])
    )
    f = facts(
        [h], ents, today=D0 + timedelta(days=30), confs=[Confirmation(1, D0 + timedelta(days=14))]
    )
    o = streaks.occurrences(f, h)
    assert [x.outcome for x in o if x.unit == "week"][:3] == ["success", "success", "miss"]
    st = streaks.streak_stats(o)
    assert st.longest == 2
    # periods after the confirmed shortfall have no entries and no confirmation: unlogged
    assert st.current == 0


def test_success_runs_for_awards():
    o, _ = occs([FULL] * 8 + [MISSED] + [FULL] * 3)
    assert streaks.success_runs(o, 7) == [(D0, 8)]


def test_rolling_consistency_window():
    f = facts([habit()], entries(1, D0, [FULL] * 3 + [MISSED] * 4), today=D0 + timedelta(days=6))
    assert streaks.rolling_consistency(f, f.habits[0], 7) == pytest.approx(100 * 3 / 7)


# ------------------------------------------------------------------ goals


def test_numeric_progress_both_directions():
    assert numeric_progress(0, 6, 12).percent == pytest.approx(50)
    assert numeric_progress(80, 70, 60, "decrease").percent == pytest.approx(50)  # weight loss
    assert numeric_progress(60, 62, 50, "decrease").raw < 0  # moved the wrong way
    assert numeric_progress(60, 62, 50, "decrease").percent == 0


def test_overshoot_is_bounded_for_display_but_kept_raw():
    p = numeric_progress(0, 15, 10)
    assert p.percent == 100.0 and p.raw == pytest.approx(1.5) and p.complete


def test_equal_endpoints_are_explicit():
    assert numeric_progress(10, 10, 10).complete
    assert not numeric_progress(10, 9, 10, "increase").complete
    assert numeric_progress(10, 9, 10, "decrease").complete


def test_milestones_weighting_and_empty():
    p = milestone_progress([(3, True), (1, False)])
    assert p.percent == pytest.approx(75)
    assert milestone_progress([]).percent is None
    assert goal_progress("project", milestones=[]).percent == 0.0


def test_binary_and_qualitative():
    assert goal_progress("binary", done=True).complete
    assert goal_progress("binary", done=False).percent == 0
    assert goal_progress("qualitative", assessed_percent=60).percent == 60
    assert goal_progress("qualitative", assessed_percent=None).percent is None
    assert goal_progress("qualitative", assessed_percent=140).percent == 100


def test_goal_score_is_weighted_and_empty_is_na():
    assert goal_score([(5, 100.0), (1, 0.0)]) == pytest.approx(500 / 6)
    assert goal_score([(3, None)]) is None
    assert goal_score([]) is None
