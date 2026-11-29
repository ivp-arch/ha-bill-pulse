"""ARERA time-band calendar (deliberation 181/06, Tabella 1)."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.bill_pulse.providers.arera_bands import band_of, split_by_band

ROME = ZoneInfo("Europe/Rome")


def at(year, month, day, hour):
    return datetime(year, month, day, hour, tzinfo=ROME)


# 2026-03-02 is a Monday, 2026-03-07 a Saturday, 2026-03-08 a Sunday.
@pytest.mark.parametrize(
    ("hour", "expected"),
    [(0, "F3"), (6, "F3"), (7, "F2"), (8, "F1"), (18, "F1"), (19, "F2"), (22, "F2"), (23, "F3")],
)
def test_weekday_boundaries(hour, expected):
    assert band_of(at(2026, 3, 2, hour)) == expected


@pytest.mark.parametrize(
    ("hour", "expected"),
    [(6, "F3"), (7, "F2"), (12, "F2"), (22, "F2"), (23, "F3")],
)
def test_saturday(hour, expected):
    assert band_of(at(2026, 3, 7, hour)) == expected


@pytest.mark.parametrize("hour", [0, 7, 12, 19, 23])
def test_sunday_is_f3(hour):
    assert band_of(at(2026, 3, 8, hour)) == "F3"


@pytest.mark.parametrize(
    "month_day",
    [(1, 1), (1, 6), (4, 25), (5, 1), (6, 2), (8, 15), (11, 1), (12, 8), (12, 25), (12, 26)],
)
@pytest.mark.parametrize("year", [2025, 2026])
def test_fixed_holidays_are_f3_all_day(year, month_day):
    # At noon a non-holiday Monday-Saturday is F1 or F2, so F3 can only come from the holiday.
    for hour in (7, 12, 20):
        assert band_of(at(year, *month_day, hour)) == "F3"


def test_october_4th_is_a_working_day():
    assert date(2027, 10, 4).weekday() == 0
    assert band_of(at(2027, 10, 4, 12)) == "F1"


@pytest.mark.parametrize("day", [date(2025, 4, 21), date(2026, 4, 6), date(2027, 3, 29), date(2028, 4, 17)])
def test_easter_monday_is_f3(day):
    assert day.weekday() == 0
    assert band_of(at(day.year, day.month, day.day, 12)) == "F3"
    # The following Tuesday is an ordinary working day.
    nxt = day + timedelta(days=1)
    assert band_of(at(nxt.year, nxt.month, nxt.day, 12)) == "F1"


def test_band_uses_rome_time_for_utc_input():
    # 2026-01-12 06:00 UTC = 07:00 Rome (Monday): F2.  05:00 UTC = 06:00 Rome: F3.
    assert band_of(datetime(2026, 1, 12, 6, tzinfo=timezone.utc)) == "F2"
    assert band_of(datetime(2026, 1, 12, 5, tzinfo=timezone.utc)) == "F3"
    # Summer: 05:00 UTC = 07:00 Rome (CEST).
    assert band_of(datetime(2026, 7, 13, 5, tzinfo=timezone.utc)) == "F2"


def test_naive_datetime_is_rejected():
    with pytest.raises(ValueError):
        band_of(datetime(2026, 3, 2, 12))
    with pytest.raises(ValueError):
        split_by_band([(datetime(2026, 3, 2, 12), 1.0)])


def _utc_day_hours(start_utc, count):
    return [(start_utc + timedelta(hours=i), 1.0) for i in range(count)]


def test_split_empty_has_all_keys():
    assert split_by_band([]) == {"F1": 0.0, "F2": 0.0, "F3": 0.0}


def test_split_regular_monday():
    hours = [(at(2026, 3, 2, h), 1.0) for h in range(24)]
    assert split_by_band(hours) == {"F1": 11.0, "F2": 5.0, "F3": 8.0}


def test_split_saturday_and_sunday():
    sat = split_by_band([(at(2026, 3, 7, h), 1.0) for h in range(24)])
    assert sat == {"F1": 0.0, "F2": 16.0, "F3": 8.0}
    sun = split_by_band([(at(2026, 3, 8, h), 1.0) for h in range(24)])
    assert sun == {"F1": 0.0, "F2": 0.0, "F3": 24.0}


def test_spring_forward_day_has_23_hours():
    # Sunday 2026-03-29: Rome midnight is 2026-03-28 23:00 UTC, the day ends 2026-03-29 22:00 UTC.
    hours = _utc_day_hours(datetime(2026, 3, 28, 23, tzinfo=timezone.utc), 23)
    assert hours[-1][0].astimezone(ROME).date() == date(2026, 3, 29)
    assert (hours[-1][0] + timedelta(hours=1)).astimezone(ROME).date() == date(2026, 3, 30)
    assert split_by_band(hours) == {"F1": 0.0, "F2": 0.0, "F3": 23.0}  # Sunday
    # Monday after the change: 22:00 UTC on the 29th is 00:00 CEST on the 30th.
    monday = _utc_day_hours(datetime(2026, 3, 29, 22, tzinfo=timezone.utc), 24)
    assert split_by_band(monday) == {"F1": 11.0, "F2": 5.0, "F3": 8.0}


def test_fall_back_day_has_25_hours():
    # Sunday 2026-10-25: Rome midnight is 2026-10-24 22:00 UTC; the day lasts 25 hours.
    hours = _utc_day_hours(datetime(2026, 10, 24, 22, tzinfo=timezone.utc), 25)
    assert (hours[-1][0] + timedelta(hours=1)).astimezone(ROME).date() == date(2026, 10, 26)
    assert split_by_band(hours) == {"F1": 0.0, "F2": 0.0, "F3": 25.0}
    # The repeated 02:00-03:00 hour yields two distinct instants, both F3.
    repeated = [datetime(2026, 10, 25, 0, tzinfo=timezone.utc), datetime(2026, 10, 25, 1, tzinfo=timezone.utc)]
    assert [band_of(m) for m in repeated] == ["F3", "F3"]
    # Monday 2026-10-26 starts at 23:00 UTC on the 25th.
    monday = _utc_day_hours(datetime(2026, 10, 25, 23, tzinfo=timezone.utc), 24)
    assert split_by_band(monday) == {"F1": 11.0, "F2": 5.0, "F3": 8.0}


def test_split_sum_equals_input_sum():
    start = datetime(2026, 3, 27, 0, tzinfo=timezone.utc)
    hours = [(start + timedelta(hours=i), (i % 7) * 0.137 + 0.01) for i in range(24 * 5)]
    result = split_by_band(hours)
    assert sum(result.values()) == pytest.approx(sum(v for _, v in hours))
    assert set(result) == {"F1", "F2", "F3"}
