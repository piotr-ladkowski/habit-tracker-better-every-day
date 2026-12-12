from datetime import date, timedelta

import pytest
from app.domain.scoring import change_pp, score_window, team_is_final, team_score
from app.domain.types import FULL, MINIMUM, MISSED, WEEKLY, Confirmation, Pause

from tests.helpers import all_full, entries, facts, habit, version

D0 = date(2025, 3, 3)  # a Monday
TODAY = date(2025, 3, 31)


def window(f, start=D0, days=7):
    return score_window(f, start, start + timedelta(days=days - 1))


def test_all_full_is_100_percent():
    h = habit()
    s = window(facts([h], all_full(1, D0, 7)))
    assert s.habit_score == pytest.approx(100.0)
    assert s.consistency_score == pytest.approx(100.0)
    assert s.is_final


def test_all_minimum_is_50_habit_and_100_consistency():
    s = window(facts([habit()], entries(1, D0, [MINIMUM] * 7)))
    assert s.habit_score == pytest.approx(50.0)
    assert s.consistency_score == pytest.approx(100.0)


def test_worked_example_four_full_three_minimum():
    s = window(facts([habit()], entries(1, D0, [FULL] * 4 + [MINIMUM] * 3)))
    assert s.habit_score == pytest.approx(100 * 5.5 / 7)  # 78.57%
    assert s.consistency_score == pytest.approx(100.0)


def test_missing_data_never_improves_results():
    complete = window(facts([habit()], entries(1, D0, [FULL] * 6 + [MISSED])))
    unlogged = window(facts([habit()], entries(1, D0, [FULL] * 6)))
    assert unlogged.habit_score == complete.habit_score  # unknown earns nothing, like a miss
    assert not unlogged.is_final and unlogged.state == "incomplete"
    assert complete.is_final


def test_weights_are_independent_and_high_priority_miss_hurts_more():
    heavy = habit(1, [version(1, weight=5)])
    light = habit(2, [version(2, weight=1)])
    ents = all_full(1, D0, 7) + entries(2, D0, [MISSED] * 7)
    s = window(facts([heavy, light], ents))
    assert s.habit_score == pytest.approx(100 * 5 / 6)
    ents = entries(1, D0, [MISSED] * 7) + all_full(2, D0, 7)
    assert window(facts([heavy, light], ents)).habit_score == pytest.approx(100 * 1 / 6)


def test_more_habits_or_frequency_do_not_add_weight():
    one = window(facts([habit(1)], all_full(1, D0, 7)))
    two = window(facts([habit(1), habit(2)], all_full(1, D0, 7) + all_full(2, D0, 7)))
    assert one.habit_score == two.habit_score == pytest.approx(100.0)


def test_empty_denominator_is_na():
    s = window(facts([]))
    assert s.habit_score is None and s.consistency_score is None and s.completeness is None
    assert s.state == "no_data"
    s2 = window(facts([habit()], today=D0 - timedelta(days=30)))  # window entirely in the future
    assert s2.habit_score is None


def test_future_days_are_excluded():
    f = facts([habit()], all_full(1, D0, 3), today=D0 + timedelta(days=2))
    s = window(f)
    assert s.due_items == 3  # Mon, Tue, Wed only
    assert s.habit_score == pytest.approx(100.0)
    assert not s.is_final  # the window still contains today


def test_split_version_with_identical_rules_leaves_result_unchanged():
    ents = entries(1, D0, [FULL, FULL, MINIMUM, MISSED, FULL, MINIMUM, FULL])
    whole = window(facts([habit(1, [version(1, frm=date(2025, 1, 1))])], ents))
    split = window(
        facts(
            [habit(1, [version(1, frm=date(2025, 1, 1)), version(1, frm=D0 + timedelta(days=3))])],
            ents,
        )
    )
    assert split.habit_score == pytest.approx(whole.habit_score)
    assert split.consistency_score == pytest.approx(whole.consistency_score)


def test_versions_use_their_own_weight_and_credit_for_the_days_they_covered():
    # first 3 days weight 1 / min credit 0.5, last 4 days weight 5 / min credit 1.0
    h = habit(
        1,
        [
            version(1, frm=date(2025, 1, 1), weight=1),
            version(1, frm=D0 + timedelta(days=3), weight=5, min_credit=1.0),
        ],
    )
    ents = entries(1, D0, [MISSED] * 3 + [MINIMUM] * 4)
    s = window(facts([h], ents))
    # segment weights: 1*3/7 and 5*4/7; rates 0 and 1
    assert s.habit_score == pytest.approx(100 * (5 * 4 / 7) / (1 * 3 / 7 + 5 * 4 / 7))


def test_correction_uses_version_valid_then_not_todays_settings():
    old = version(1, frm=date(2025, 1, 1), min_credit=0.5)
    new = version(1, frm=D0 + timedelta(days=7), min_credit=0.2)
    h = habit(1, [old, new])
    s = window(facts([h], entries(1, D0, [MINIMUM] * 7)))
    assert s.habit_score == pytest.approx(50.0)


def test_weekday_schedule_only_counts_scheduled_days():
    h = habit(1, [version(1, schedule="weekdays", weekdays=(0, 2, 4))])
    s = window(facts([h], entries(1, D0, [FULL, None, FULL, None, MINIMUM])))
    assert s.due_items == 3
    assert s.habit_score == pytest.approx(100 * 2.5 / 3)


def test_pause_removes_days_from_target():
    pauses = [Pause(D0 + timedelta(days=5), D0 + timedelta(days=6))]
    s = window(facts([habit()], all_full(1, D0, 5), pauses=pauses))
    assert s.due_items == 5 and s.habit_score == pytest.approx(100.0) and s.is_final


def test_habit_specific_pause_does_not_affect_other_habits():
    pauses = [Pause(D0, D0 + timedelta(days=6), habit_id=1)]
    f = facts([habit(1), habit(2)], all_full(2, D0, 7), pauses=pauses)
    s = window(f)
    assert 1 not in s.habits or s.habits[1].target == 0
    assert s.habit_score == pytest.approx(100.0)


def test_activation_and_deactivation_dates():
    h = habit(
        1,
        [
            version(1, frm=D0 + timedelta(days=2)),
            version(1, frm=D0 + timedelta(days=5), active=False),
        ],
    )
    s = window(facts([h], all_full(1, D0 + timedelta(days=2), 3)))
    assert s.due_items == 3 and s.habit_score == pytest.approx(100.0)


# ---------------- flexible quotas -----------------


def workout(n=3, **kw):
    return habit(1, [version(1, schedule=WEEKLY, n=n, **kw)])


def test_three_minimum_workouts_out_of_three_is_100_consistency_50_habit():
    ents = entries(1, D0, [MINIMUM, None, MINIMUM, None, MINIMUM])
    s = window(facts([workout()], ents, today=D0 + timedelta(days=8)))
    st = s.habits[1]
    assert st.qualifying == 3 and st.credit == pytest.approx(1.5)
    assert s.consistency_score == pytest.approx(100.0)
    assert s.habit_score == pytest.approx(50.0)
    assert s.is_final


def test_extra_full_replaces_a_minimum_for_credit_and_caps_apply():
    ents = entries(1, D0, [MINIMUM, MINIMUM, MINIMUM, FULL, FULL])
    s = window(facts([workout()], ents, today=D0 + timedelta(days=8)))
    st = s.habits[1]
    assert st.credit == pytest.approx(2.5)  # Full, Full, Minimum
    assert st.closed_quotas[0].extras == 2
    # never exceeds 100% however much extra is logged
    ents = entries(1, D0, [FULL] * 6)
    assert window(
        facts([workout()], ents, today=D0 + timedelta(days=8))
    ).habit_score == pytest.approx(100.0)


def test_unscheduled_day_does_not_fail_a_flexible_quota():
    ents = entries(1, D0 + timedelta(days=1), [FULL, FULL, FULL])  # nothing on Monday
    s = window(facts([workout()], ents, today=D0 + timedelta(days=8)))
    assert s.habit_score == pytest.approx(100.0)


def test_four_eligible_days_reduce_target_from_three_to_two():
    pauses = [Pause(D0, D0 + timedelta(days=2))]  # Mon-Wed paused -> 4 eligible days
    ents = entries(1, D0 + timedelta(days=3), [FULL, FULL])
    s = window(facts([workout()], ents, pauses=pauses, today=D0 + timedelta(days=8)))
    assert s.habits[1].closed_quotas[0].target == 2
    assert s.habit_score == pytest.approx(100.0)


def test_zero_eligible_days_means_no_target():
    pauses = [Pause(D0, D0 + timedelta(days=6))]
    s = window(facts([workout()], pauses=pauses, today=D0 + timedelta(days=8)))
    assert s.habit_score is None and s.due_items == 0


def test_mid_period_start_scales_the_target():
    h = habit(1, [version(1, frm=D0 + timedelta(days=3), schedule=WEEKLY, n=3)])  # starts Thu
    s = window(facts([h], entries(1, D0 + timedelta(days=3), [FULL]), today=D0 + timedelta(days=8)))
    assert s.habits[1].closed_quotas[0].eligible_days == 4
    assert s.habits[1].closed_quotas[0].target == 2


def test_open_quota_is_shown_separately_and_not_scored():
    ents = entries(1, D0, [FULL])
    s = window(facts([workout()], ents, today=D0 + timedelta(days=2)))
    assert s.habit_score is None
    assert len(s.open_quota_list) == 1 and s.open_quota_list[0].remaining == 2


def test_closed_incomplete_vs_confirmed_shortfall():
    ents = entries(1, D0, [FULL])
    today = D0 + timedelta(days=8)
    s = window(facts([workout()], ents, today=today))
    assert s.habit_score == pytest.approx(100 / 3)  # provisional: unknowns earn nothing
    assert s.state == "incomplete" and not s.is_final
    s2 = window(facts([workout()], ents, today=today, confs=[Confirmation(1, D0)]))
    assert s2.state == "final" and s2.habit_score == pytest.approx(100 / 3)


def test_met_quota_resolves_automatically():
    s = window(facts([workout()], all_full(1, D0, 3), today=D0 + timedelta(days=8)))
    assert s.state == "final"


def test_quota_attributed_once_when_report_cuts_through_the_week():
    ents = entries(1, D0, [FULL, FULL, FULL])
    today = D0 + timedelta(days=30)
    f = facts([workout()], ents, today=today)
    first_half = score_window(f, D0, D0 + timedelta(days=2))
    second_half = score_window(f, D0 + timedelta(days=3), D0 + timedelta(days=9))
    assert first_half.due_items == 0  # period ends after this window
    assert second_half.due_items == 1  # attributed here, by end date
    whole = score_window(f, D0, D0 + timedelta(days=9))
    assert whole.due_items == 1


def test_monthly_quota():
    h = habit(1, [version(1, frm=date(2025, 1, 1), schedule="monthly", n=2)])
    ents = entries(1, date(2025, 2, 3), [FULL]) + entries(1, date(2025, 2, 20), [MINIMUM])
    s = score_window(facts([h], ents, today=date(2025, 3, 5)), date(2025, 2, 1), date(2025, 2, 28))
    assert s.habit_score == pytest.approx(75.0) and s.is_final


def test_transition_daily_to_weekly_never_double_counts_days():
    h = habit(
        1,
        [
            version(1, frm=date(2025, 1, 1)),
            version(1, frm=D0 + timedelta(days=7), schedule=WEEKLY, n=3),
        ],
    )
    ents = all_full(1, D0, 7) + entries(1, D0 + timedelta(days=7), [FULL, FULL, FULL])
    s = score_window(facts([h], ents, today=D0 + timedelta(days=20)), D0, D0 + timedelta(days=13))
    st = s.habits[1]
    assert st.target == 7 + 3  # 7 daily opportunities + a 3-per-week quota
    assert s.habit_score == pytest.approx(100.0)


def test_team_score_and_final_gate():
    a = window(facts([habit(1)], all_full(1, D0, 7)))
    b = window(facts([habit(1)], entries(1, D0, [MINIMUM] * 7)))
    assert team_score(a.habit_score, b.habit_score) == pytest.approx(75.0)
    assert team_score(a.habit_score, None) is None
    assert team_is_final(a, b)
    c = window(facts([habit(1)], all_full(1, D0, 3)))
    assert not team_is_final(a, c)


def test_change_in_percentage_points_uses_comparable_windows():
    assert change_pp(80.0, 70.0) == pytest.approx(10.0)
    assert change_pp(None, 70.0) is None
