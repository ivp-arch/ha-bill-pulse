"""Eni Plenitude provider adapter: consumption history for the Energy dashboard statistics."""

import dataclasses
from datetime import UTC, date, datetime, time, timedelta

import pytest
from aiohttp import ClientConnectionError

from custom_components.bill_pulse.models import Granularity, Reading, Utility
from custom_components.bill_pulse.providers.base import ProviderAuthError, ProviderError

from .plenitude_helpers import (
    OCT_25,
    OCT_25_VALUES,
    ROME,
    day_view_at,
    day_view_without_times,
    fill,
    gigya_error,
    hours_in,
    install,
    load,
    make_provider,
)

STORED = {"email": "test@example.com", "login_token": "lt-stored"}


def last_hour(day: date) -> datetime:
    """Start (UTC) of the last hour of a local day, as the importer passes `after`."""
    return datetime.combine(day + timedelta(days=1), time.min, ROME).astimezone(UTC) - timedelta(hours=1)


def without_start(supply):
    return dataclasses.replace(supply, private_ref={**supply.private_ref, "offer_start": None})


def days(readings: list[Reading]) -> list[date]:
    return sorted({r.start.astimezone(ROME).date() for r in readings})


@pytest.fixture
async def plen(hass, aioclient_mock, freezer):
    """Electricity supply started 1 October 2026; today is 5 December 2026 (Rome)."""
    freezer.move_to("2026-12-05 09:00:00+01:00")
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    [supply] = await provider.async_list_supplies()
    assert supply.private_ref["offer_start"] == "01/10/2026"
    fake.calls.clear()
    return provider, supply, fake


# --- electricity: request budget ------------------------------------------------------


async def test_backfill_advances_31_days_per_call(plen, freezer):
    provider, supply, fake = plen
    for month in (10, 11, 12):
        fill(fake, 2026, month)

    first = await provider.async_fetch_history(supply, None)
    assert len(fake.day_requests()) == 31
    assert days(first) == [date(2026, 10, 1) + timedelta(days=i) for i in range(31)]
    assert fake.max_in_flight == 3

    fake.calls.clear()
    second = await provider.async_fetch_history(supply, last_hour(date(2026, 10, 31)))
    assert len(fake.day_requests()) == 31
    assert days(second)[0] == date(2026, 11, 1) and days(second)[-1] == date(2026, 12, 1)

    fake.calls.clear()
    third = await provider.async_fetch_history(supply, last_hour(date(2026, 12, 1)))
    assert fake.day_requests() == ["2026-12-02"]  # 5 December - 3 days, nothing newer
    assert days(third) == [date(2026, 12, 2)]

    # Up to date: nothing to ask until a day becomes 3 days old.
    fake.calls.clear()
    assert await provider.async_fetch_history(supply, last_hour(date(2026, 12, 2))) == []
    assert fake.calls == []

    freezer.move_to("2026-12-06 09:00:00+01:00")
    readings = await provider.async_fetch_history(supply, last_hour(date(2026, 12, 2)))
    assert fake.day_requests() == ["2026-12-03"]
    assert days(readings) == [date(2026, 12, 3)]


async def test_hours_are_placed_from_local_midnight(plen):
    provider, supply, fake = plen
    fake.hourly[date(2026, 12, 2)] = [float(i) for i in range(24)]

    readings = await provider.async_fetch_history(supply, last_hour(date(2026, 12, 1)))

    start = datetime(2026, 12, 1, 23, tzinfo=UTC)  # local midnight of 2 December
    assert readings == [Reading(start + timedelta(hours=i), float(i), Granularity.HOUR) for i in range(24)]


async def test_without_a_start_date_history_goes_back_13_months(plen):
    provider, supply, fake = plen

    await provider.async_fetch_history(without_start(supply), None)

    asked = sorted(fake.day_requests())
    assert asked[0] == "2025-11-05" and len(asked) == 31


async def test_the_13_months_limit_beats_an_older_start_date(plen):
    provider, supply, fake = plen
    old = dataclasses.replace(supply, private_ref={**supply.private_ref, "offer_start": "01/01/2020"})

    await provider.async_fetch_history(old, None)

    assert min(fake.day_requests()) == "2025-11-05"


async def test_resumes_the_day_after_the_last_written_hour(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)

    readings = await provider.async_fetch_history(supply, last_hour(date(2026, 11, 20)))

    assert min(fake.day_requests()) == "2026-11-21"
    assert days(readings)[0] == date(2026, 11, 21)


async def test_empty_days_do_not_stall_the_backfill(plen):
    # No start date and data only from November: the first batches find
    # nothing, yet the backfill moves on (each empty batch asked twice).
    provider, supply, fake = plen
    supply = without_start(supply)
    fill(fake, 2026, 11)

    asked: list[str] = []
    readings: list[Reading] = []
    for _ in range(30):
        fake.calls.clear()
        readings = await provider.async_fetch_history(supply, None)
        asked += fake.day_requests()
        if readings:
            break
    assert readings and days(readings)[0] == date(2026, 11, 1)
    assert max(asked.count(day) for day in asked) == 2


async def test_a_single_empty_answer_does_not_skip(plen):
    provider, supply, fake = plen
    supply = without_start(supply)
    assert await provider.async_fetch_history(supply, None) == []
    fill(fake, 2025, 11)
    fake.calls.clear()

    readings = await provider.async_fetch_history(supply, None)

    assert min(fake.day_requests()) == "2025-11-05"
    assert days(readings)[0] == date(2025, 11, 5)


async def test_a_recent_empty_batch_is_never_skipped(plen):
    # Nov 1 - Dec 1 ends at today - 4: the portal may still publish it.
    provider, supply, fake = plen
    after = last_hour(date(2026, 10, 31))
    for _ in range(3):
        assert await provider.async_fetch_history(supply, after) == []
    fill(fake, 2026, 11)
    fake.calls.clear()

    readings = await provider.async_fetch_history(supply, after)

    assert min(fake.day_requests()) == "2026-11-01"
    assert days(readings)[0] == date(2026, 11, 1)


async def test_an_empty_last_day_is_asked_again(plen):
    # The latest day may not be on the portal yet: it is not passed over.
    provider, supply, fake = plen
    after = last_hour(date(2026, 12, 1))
    assert await provider.async_fetch_history(supply, after) == []
    fake.calls.clear()
    fake.hourly[date(2026, 12, 2)] = [1.0] * 24
    assert days(await provider.async_fetch_history(supply, after)) == [date(2026, 12, 2)]


# --- electricity: clock changes and dirty values ---------------------------------------


async def test_a_day_written_up_to_some_hour_is_asked_again(plen):
    # The last 4 hours were null: the importer wrote up to 19:00 local, so
    # the day is asked again until its last hour is written.
    provider, supply, fake = plen
    day = date(2026, 12, 2)
    fake.hourly[day] = [1.0] * 20 + [None] * 4
    readings = await provider.async_fetch_history(supply, last_hour(date(2026, 12, 1)))
    assert len(readings) == 20
    after = readings[-1].start

    fake.hourly[day] = [1.0] * 20 + [2.0] * 4
    fake.calls.clear()
    readings = await provider.async_fetch_history(supply, after)

    assert fake.day_requests() == ["2026-12-02"]
    assert [r.value for r in readings if r.start > after] == [2.0] * 4


async def test_autumn_clock_change_day_has_25_hours(plen):
    provider, supply, fake = plen
    day = date(2026, 10, 25)
    assert hours_in(day) == 25
    fake.hourly[day] = [float(i) for i in range(25)]

    readings = await provider.async_fetch_history(supply, last_hour(day - timedelta(days=1)))

    on_day = [r for r in readings if r.start.astimezone(ROME).date() == day]
    start = datetime(2026, 10, 24, 22, tzinfo=UTC)
    assert on_day == [Reading(start + timedelta(hours=i), float(i), Granularity.HOUR) for i in range(25)]


async def test_spring_clock_change_day_has_23_hours(plen):
    provider, supply, fake = plen
    day = date(2026, 3, 29)
    assert hours_in(day) == 23
    fake.hourly[day] = [float(i) for i in range(23)]

    readings = await provider.async_fetch_history(without_start(supply), last_hour(day - timedelta(days=1)))

    on_day = [r for r in readings if r.start.astimezone(ROME).date() == day]
    start = datetime(2026, 3, 28, 23, tzinfo=UTC)
    assert on_day == [Reading(start + timedelta(hours=i), float(i), Granularity.HOUR) for i in range(23)]


async def test_real_autumn_clock_change_day_is_placed_by_start_time(plen):
    # 25 October 2026 as the portal gave it: 21 values for a 25-hour day.
    provider, supply, fake = plen
    day = date(2026, 10, 25)
    fake.views[("0", day)] = day_view_at(day, OCT_25)

    readings = await provider.async_fetch_history(supply, last_hour(day - timedelta(days=1)))

    on_day = [r for r in readings if r.start.astimezone(ROME).date() == day]
    hours = [datetime(2026, 10, 25, 0, tzinfo=UTC)] + [datetime(2026, 10, 25, h, tzinfo=UTC) for h in range(2, 22)]
    assert [r.start for r in on_day] == hours
    assert [r.value for r in on_day] == OCT_25_VALUES
    assert round(sum(r.value for r in on_day), 3) == 3.91  # the day's total in the month view


async def test_autumn_day_with_24_values_keeps_the_total(plen):
    # 24 values on a 25-hour day, the repeated 02:00 missing: no hour is shifted.
    provider, supply, fake = plen
    day = date(2026, 10, 25)
    offsets = [h * 3600 for h in range(25) if h != 3]  # 3 h after midnight: the second 02:00
    fake.views[("0", day)] = day_view_at(day, [(o, 1.0) for o in offsets])

    readings = await provider.async_fetch_history(supply, last_hour(day - timedelta(days=1)))

    on_day = [r for r in readings if r.start.astimezone(ROME).date() == day]
    assert len(on_day) == 24 and sum(r.value for r in on_day) == 24.0
    assert datetime(2026, 10, 25, 1, tzinfo=UTC) not in [r.start for r in on_day]
    assert on_day[-1].start == datetime(2026, 10, 25, 22, tzinfo=UTC)  # 23:00 winter time


async def test_spring_day_with_a_missing_value_is_placed_by_start_time(plen):
    # 22 values on a 23-hour day (29 March 2026): the hour after 03:00 is missing.
    provider, supply, fake = plen
    day = date(2026, 3, 29)
    offsets = [h * 3600 for h in range(23) if h != 3]
    fake.views[("0", day)] = day_view_at(day, [(o, float(i)) for i, o in enumerate(offsets)])

    readings = await provider.async_fetch_history(without_start(supply), last_hour(day - timedelta(days=1)))

    on_day = [r for r in readings if r.start.astimezone(ROME).date() == day]
    start = datetime(2026, 3, 28, 23, tzinfo=UTC)
    assert [r.start for r in on_day] == [start + timedelta(seconds=o) for o in offsets]
    assert [r.value for r in on_day] == [float(i) for i in range(22)]


@pytest.mark.parametrize(
    "entries",
    [
        None,                                            # no startTime
        [(h * 3600 + 900, 1.0) for h in range(24)],      # not on the hour
        [(h * 3600, 1.0) for h in range(23)] + [(25 * 3600, 1.0)],  # after the day
        [(0, 1.0), (3600, 1.0)] + [(3600, 1.0)] * 22,    # not increasing
    ],
)
async def test_a_day_whose_values_cannot_be_placed_is_skipped(plen, entries):
    provider, supply, fake = plen
    fill(fake, 2026, 10)
    day = date(2026, 10, 25)
    if entries is None:
        fake.views[("0", day)] = day_view_without_times(day, [1.0] * 24)
    else:
        fake.views[("0", day)] = day_view_at(day, entries)

    readings = await provider.async_fetch_history(supply, None)

    assert day not in days(readings)
    assert date(2026, 10, 24) in days(readings) and date(2026, 10, 26) in days(readings)


async def test_invalid_hour_values_are_dropped_one_by_one(plen):
    provider, supply, fake = plen
    day = date(2026, 12, 2)
    fake.hourly[day] = [1.0, None, -2.0, "NaN", "inf", "0,5", True, {}] + [0.0] * 16

    readings = await provider.async_fetch_history(supply, last_hour(date(2026, 12, 1)))

    start = datetime(2026, 12, 1, 23, tzinfo=UTC)
    assert [(r.start - start) // timedelta(hours=1) for r in readings] == [0, 5] + list(range(8, 24))
    assert [r.value for r in readings[:2]] == [1.0, 0.5]


# --- electricity: errors ---------------------------------------------------------------


async def test_a_failed_day_fails_the_call(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    original = fake._consumptions

    async def failing(body):
        if body["type"] == "0" and body["endTime"].startswith("2026-11-09"):
            raise ClientConnectionError()
        return await original(body)

    fake._consumptions = failing
    with pytest.raises(ProviderError):
        await provider.async_fetch_history(supply, last_hour(date(2026, 10, 31)))


async def test_session_refused_during_history_is_auth_error(plen):
    provider, supply, fake = plen
    fake.jwt = [gigya_error(403005)]

    async def expired(body):
        return 406

    fake._consumptions = expired
    with pytest.raises(ProviderAuthError):
        await provider.async_fetch_history(supply, last_hour(date(2026, 11, 30)))


async def test_supply_without_analysis_ids_is_provider_error(hass, aioclient_mock, freezer):
    freezer.move_to("2026-12-05 09:00:00+01:00")
    fake = install(aioclient_mock)
    fake.profile = [400]
    provider = make_provider(hass, STORED)
    [supply] = await provider.async_list_supplies()
    with pytest.raises(ProviderError):
        await provider.async_fetch_history(supply, None)
    assert fake.count("consumptions") == 0


# --- gas ------------------------------------------------------------------------------


@pytest.fixture
async def gas(hass, aioclient_mock, freezer):
    """Gas supply (offer start 1 March 2025); today is 5 December 2026 (Rome)."""
    freezer.move_to("2026-12-05 09:00:00+01:00")
    fake = install(aioclient_mock)
    item = {**load("supplies_dual.json")["fornitura"][1], "flagMidori": True, "status": "ATTIVO"}
    fake.supplies = [{"fornitura": [item]}]
    fake.profile = [{"fornitureClienteMidori4FE": [load("profile_dual.json")["fornitureClienteMidori4FE"][1]]}]
    provider = make_provider(hass, STORED)
    [supply] = await provider.async_list_supplies()
    assert supply.utility is Utility.GAS
    fake.calls.clear()
    return provider, supply, fake


def month_start(year: int, month: int) -> datetime:
    return datetime(year, month, 1, tzinfo=ROME)


async def test_gas_history_is_closed_months_at_local_midnight(gas):
    provider, supply, fake = gas
    fake.gas_months = {(2025, 10): 9.0, (2025, 12): 20.5, (2026, 1): 30.0, (2026, 11): 15.0, (2026, 12): 3.0}

    readings = await provider.async_fetch_history(supply, None)

    # From November 2025 (13 months back) to November 2026; December is open,
    # months without a reading (0) are not imported.
    assert readings == [
        Reading(month_start(2025, 12), 20.5, Granularity.MONTH),
        Reading(month_start(2026, 1), 30.0, Granularity.MONTH),
        Reading(month_start(2026, 11), 15.0, Granularity.MONTH),
    ]
    assert readings[0].start.astimezone(UTC) == datetime(2025, 11, 30, 23, tzinfo=UTC)
    assert fake.views_asked() == ["3", "3"]


async def test_gas_history_resumes_after_the_last_month(gas):
    provider, supply, fake = gas
    fake.gas_months = {(2025, 12): 20.5, (2026, 10): 12.0, (2026, 11): 15.0}

    readings = await provider.async_fetch_history(supply, month_start(2026, 10).astimezone(UTC))

    assert readings == [Reading(month_start(2026, 11), 15.0, Granularity.MONTH)]
    assert fake.views_asked() == ["3"]


async def test_gas_history_up_to_date_asks_nothing(gas):
    provider, supply, fake = gas
    assert await provider.async_fetch_history(supply, month_start(2026, 11).astimezone(UTC)) == []
    assert fake.calls == []


async def test_gas_history_starts_with_the_supply(gas):
    provider, supply, fake = gas
    later = dataclasses.replace(supply, private_ref={**supply.private_ref, "offer_start": "15/02/2026"})
    fake.gas_months = {(2026, 1): 30.0, (2026, 2): 25.0}

    readings = await provider.async_fetch_history(later, None)

    assert readings == [Reading(month_start(2026, 2), 25.0, Granularity.MONTH)]
    assert fake.views_asked() == ["3"]


async def test_gas_history_drops_dirty_values(gas):
    provider, supply, fake = gas
    fake.gas_months = {(2026, 9): -4.0, (2026, 10): float("nan"), (2026, 11): 15.0}
    readings = await provider.async_fetch_history(supply, month_start(2026, 8).astimezone(UTC))
    assert readings == [Reading(month_start(2026, 11), 15.0, Granularity.MONTH)]
