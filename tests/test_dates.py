from datetime import UTC, date, datetime, timedelta

import pytest
from app.domain.dates import (
    add_months,
    daterange,
    local_today,
    month_bounds,
    period_containing,
    periods_ending_in,
    previous_equivalent,
    week_start_of,
)


def test_week_starts_monday_by_default_and_sunday_on_request():
    d = date(2025, 3, 5)  # Wednesday
    assert week_start_of(d) == date(2025, 3, 3)
    assert week_start_of(d, 6) == date(2025, 3, 2)
    assert week_start_of(date(2025, 3, 2)) == date(2025, 2, 24)  # Sunday belongs to the week before


def test_month_boundaries_and_leap_day():
    assert month_bounds(date(2024, 2, 10)) == (date(2024, 2, 1), date(2024, 2, 29))
    assert month_bounds(date(2025, 2, 10)) == (date(2025, 2, 1), date(2025, 2, 28))
    assert period_containing("month", date(2024, 2, 29)).days == 29
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert add_months(date(2025, 1, 31), 1) == date(2025, 2, 28)
    assert add_months(date(2025, 12, 15), 1) == date(2026, 1, 15)
    assert add_months(date(2025, 1, 15), -2) == date(2024, 11, 15)


def test_local_date_follows_the_timezone_across_dst():
    # Warsaw springs forward on 2025-03-30 (UTC+1 -> UTC+2)
    just_before_midnight_utc = datetime(2025, 3, 29, 22, 30, tzinfo=UTC)  # 23:30 CET
    assert local_today("Europe/Warsaw", just_before_midnight_utc) == date(2025, 3, 29)
    after = datetime(2025, 3, 29, 23, 30, tzinfo=UTC)  # 00:30 CET on the 30th
    assert local_today("Europe/Warsaw", after) == date(2025, 3, 30)
    # day of the change: 22:30 UTC is already 00:30 next day (CEST, UTC+2)
    assert local_today("Europe/Warsaw", datetime(2025, 3, 30, 22, 30, tzinfo=UTC)) == date(
        2025, 3, 31
    )
    # autumn: 2025-10-26 02:30 occurs twice locally; the date stays the 26th for both
    assert local_today("Europe/Warsaw", datetime(2025, 10, 26, 0, 30, tzinfo=UTC)) == date(
        2025, 10, 26
    )
    assert local_today("Europe/Warsaw", datetime(2025, 10, 26, 1, 30, tzinfo=UTC)) == date(
        2025, 10, 26
    )
    assert local_today("Pacific/Auckland", after) == date(2025, 3, 30)


def test_dst_week_is_still_seven_calendar_days():
    p = period_containing("week", date(2025, 3, 30))  # contains the DST change
    assert p.days == 7 and p.start == date(2025, 3, 24) and p.end == date(2025, 3, 30)


def test_periods_ending_in_attributes_each_period_once():
    ps = periods_ending_in("week", date(2025, 3, 5), date(2025, 3, 23))
    assert [p.end for p in ps] == [date(2025, 3, 9), date(2025, 3, 16), date(2025, 3, 23)]
    assert periods_ending_in("week", date(2025, 3, 3), date(2025, 3, 8)) == []  # cuts the week
    ms = periods_ending_in("month", date(2025, 1, 15), date(2025, 3, 31))
    assert [p.end for p in ms] == [date(2025, 1, 31), date(2025, 2, 28), date(2025, 3, 31)]
    assert periods_ending_in("week", date(2025, 3, 10), date(2025, 3, 3)) == []


def test_daterange_inclusive_and_empty():
    assert list(daterange(date(2025, 1, 1), date(2025, 1, 3))) == [
        date(2025, 1, 1),
        date(2025, 1, 2),
        date(2025, 1, 3),
    ]
    assert list(daterange(date(2025, 1, 3), date(2025, 1, 1))) == []


def test_comparable_window_uses_same_elapsed_part():
    today = date(2025, 3, 4)  # Tuesday
    start, end = date(2025, 3, 3), date(2025, 3, 9)
    assert previous_equivalent("week", start, end, today) == (date(2025, 2, 24), date(2025, 2, 25))
    # a finished week compares with the whole previous week
    assert previous_equivalent("week", date(2025, 2, 24), date(2025, 3, 2), date(2025, 3, 10)) == (
        date(2025, 2, 17),
        date(2025, 2, 23),
    )


@pytest.mark.parametrize(
    ("today", "expected_end"),
    [
        (date(2025, 3, 31), date(2025, 2, 28)),  # clamps to the shorter previous month
        (date(2025, 3, 10), date(2025, 2, 10)),
    ],
)
def test_comparable_month_clamps(today, expected_end):
    s, e = month_bounds(today)
    assert previous_equivalent("month", s, e, today) == (date(2025, 2, 1), expected_end)


def test_comparable_rolling_window_is_immediately_before():
    a, b = previous_equivalent("rolling", date(2025, 3, 2), date(2025, 3, 31), date(2025, 3, 31))
    assert (b - a).days == 29 and b == date(2025, 3, 1)


def test_future_window_compare_never_crashes():
    a, b = previous_equivalent("week", date(2025, 6, 2), date(2025, 6, 8), date(2025, 3, 1))
    assert a < b or a == b
    assert (date(2025, 6, 2) - a) == timedelta(days=7)
