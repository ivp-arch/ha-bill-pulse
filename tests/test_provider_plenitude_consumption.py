"""Eni Plenitude provider adapter: monthly consumption with time bands, gas, bill."""

import json
import logging
from datetime import date

import pytest
from aiohttp import ClientConnectionError

from custom_components.bill_pulse.models import Bill, BillStatus, Consumption, Granularity, MonthToDate, NextBill, Utility
from custom_components.bill_pulse.providers.base import ProviderAuthError, ProviderError

from .plenitude_helpers import (
    PLENITUDE_FIXTURE_SECRETS,
    day_view,
    day_view_without_activity,
    OCT_25,
    OCT_25_VALUES,
    day_view_at,
    day_view_without_times,
    fill,
    gas_year_view,
    gigya_error,
    install,
    load,
    make_provider,
)

STORED = {"email": "test@example.com", "login_token": "lt-stored"}
NO_CONSUMPTION = Consumption(None, "kWh", None, Granularity.MONTH)


@pytest.fixture
async def plen(hass, aioclient_mock, freezer):
    """Provider, its electricity supply and the fake backend, on 5 December 2026 (Rome)."""
    freezer.move_to("2026-12-05 09:00:00+01:00")
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    [supply] = await provider.async_list_supplies()
    fake.calls.clear()
    return provider, supply, fake


# --- electricity: closed months kept across restarts ------------------------------


async def test_closed_month_survives_a_restart(plen, hass):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.hourly[date(2026, 12, 1)] = [1.0] * 24
    first = await provider.async_fetch_consumption(supply)
    state = provider.cache_state()
    json.dumps(state)  # stored as JSON

    again = make_provider(hass, STORED)
    again.restore_cache(state)
    [supply_again] = await again.async_list_supplies()
    fake.calls.clear()
    second = await again.async_fetch_consumption(supply_again)

    assert second == first
    assert fake.views_asked() == ["2"]  # only the month in progress, no day views


async def test_cache_state_never_holds_the_month_to_date(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.hourly[date(2026, 12, 1)] = [1.0] * 24
    await provider.async_fetch_consumption(supply)
    assert "to_date" not in json.dumps(provider.cache_state())


async def test_empty_cache_state_is_none(plen):
    provider, supply, fake = plen
    assert provider.cache_state() is None


@pytest.mark.parametrize(
    "state",
    [
        [],
        {"months": []},
        {"months": {"no-separator": {"value": 1.0}}},
        {"months": {"luce-1|2026-11": {"value": "x", "unit": "kWh"}}},
        {"months": {"luce-1|2026-11": {"value": 1.0, "unit": "kWh", "period": "2026-11",
                                        "granularity": "month", "tou": "bad"}}},
        {"months": {"luce-1|2026-11": None}},
    ],
)
async def test_unreadable_cache_state_is_ignored(plen, state):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    provider.restore_cache(state)
    consumption = await provider.async_fetch_consumption(supply)
    assert consumption.period == "2026-11" and consumption.tou is not None
    assert "0" in fake.views_asked()  # read again from the portal


# --- electricity: month to date -----------------------------------------------------
# The fixture's day is 5 December 2026: November is the last complete month,
# December is the month in progress.


async def test_month_to_date_sums_the_published_days(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    for day in range(1, 4):
        fake.hourly[date(2026, 12, day)] = [0.5] * 24

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption.period == "2026-11" and consumption.tou is not None
    assert consumption.to_date == MonthToDate(36.0, "kWh", "2026-12", date(2026, 12, 3))


async def test_month_to_date_ignores_the_zero_days_not_published_yet(plen):
    # Seen on the real portal (11 December 2026): the current month view lists
    # every day of the month, the days not published yet with 0.
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fill(fake, 2026, 12, kwh=0.0)
    for day in range(1, 4):
        fake.hourly[date(2026, 12, day)] = [1.0] * 24
    fake.hourly[date(2026, 12, 2)] = [0.0] * 24  # a real zero inside the month stays

    to_date = (await provider.async_fetch_consumption(supply)).to_date

    assert to_date == MonthToDate(48.0, "kWh", "2026-12", date(2026, 12, 3))


async def test_month_to_date_is_null_when_every_day_is_zero(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fill(fake, 2026, 12, kwh=0.0)
    assert (await provider.async_fetch_consumption(supply)).to_date is None


async def test_month_to_date_is_null_before_the_first_day(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    assert (await provider.async_fetch_consumption(supply)).to_date is None


async def test_month_to_date_skips_a_missing_day(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    for day in (1, 2, 4):
        fake.hourly[date(2026, 12, day)] = [1.0] * 24

    to_date = (await provider.async_fetch_consumption(supply)).to_date

    assert to_date == MonthToDate(72.0, "kWh", "2026-12", date(2026, 12, 4))


async def test_month_to_date_rounds_to_three_decimals(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.hourly[date(2026, 12, 1)] = [0.1] * 24
    fake.hourly[date(2026, 12, 2)] = [0.2] * 24

    assert (await provider.async_fetch_consumption(supply)).to_date.value == 7.2


async def test_month_to_date_failure_keeps_the_closed_month(plen, caplog):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.hourly[date(2026, 12, 1)] = [1.0] * 24
    original = fake._consumptions

    async def failing(body):
        if body["type"] == "2" and body["startTime"].startswith("2026-12"):
            raise ClientConnectionError()
        return await original(body)

    fake._consumptions = failing
    with caplog.at_level(logging.DEBUG):
        consumption = await provider.async_fetch_consumption(supply)

    assert consumption.period == "2026-11" and consumption.tou is not None
    assert consumption.to_date is None
    assert "3000000001" not in caplog.text and "4000000001" not in caplog.text


async def test_month_to_date_session_refused_is_auth_error(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    original = fake._consumptions

    async def refused(body):
        if body["type"] == "2" and body["startTime"].startswith("2026-12"):
            raise ProviderAuthError("refused")
        return await original(body)

    fake._consumptions = refused
    with pytest.raises(ProviderAuthError):
        await provider.async_fetch_consumption(supply)


async def test_month_to_date_is_read_again_with_the_month_in_cache(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.hourly[date(2026, 12, 1)] = [1.0] * 24
    first = await provider.async_fetch_consumption(supply)
    fake.hourly[date(2026, 12, 2)] = [1.0] * 24
    fake.calls.clear()

    second = await provider.async_fetch_consumption(supply)

    assert first.to_date.through == date(2026, 12, 1)
    assert second.to_date == MonthToDate(48.0, "kWh", "2026-12", date(2026, 12, 2))
    assert fake.views_asked() == ["2"]  # only the current month; November from the cache
    assert all(c.to_date is None for c in provider._months.values())


async def test_month_to_date_without_a_closed_month(plen):
    provider, supply, fake = plen
    fake.hourly[date(2026, 12, 1)] = [1.0] * 24

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption.value is None and consumption.period is None
    assert consumption.to_date == MonthToDate(24.0, "kWh", "2026-12", date(2026, 12, 1))


# --- electricity: month and bands ----------------------------------------------------


async def test_last_complete_month_with_bands(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)

    consumption = await provider.async_fetch_consumption(supply)

    # November 2026: 21 working days, 4 Saturdays, 5 Sundays (1 November is
    # also a holiday): F1 21x11 h, F2 21x5 + 4x16 h, F3 the other hours.
    assert consumption == Consumption(
        720.0, "kWh", "2026-11", Granularity.MONTH,
        tou={"F1": 231.0, "F2": 169.0, "F3": 320.0},
        tou_share={"F1": 32.1, "F2": 23.5, "F3": 44.4},
    )
    assert fake.views_asked() == ["2"] + ["0"] * 30 + ["2"]  # the closed month, its days, the current month
    assert sorted(fake.day_requests()) == [f"2026-11-{d:02d}" for d in range(1, 31)]


async def test_request_bodies_follow_the_web_app(plen, aioclient_mock):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    await provider.async_fetch_consumption(supply)

    bodies = [b for k, b in fake.calls if k == "consumptions"]
    common = {"clientCode": "0000000000", "contractId": "3000000001", "houseId": "4000000001"}
    assert bodies[0] == {**common, "startTime": "2026-11-01T23:00:00.000Z",
                         "endTime": "2026-11-30T23:00:00.000Z", "type": "2"}
    day = next(b for b in bodies if b["endTime"].startswith("2026-11-20"))
    assert day == {**common, "startTime": "2026-11-20T23:00:00.000Z",
                   "endTime": "2026-11-20T00:00:00.000Z", "type": "0"}
    url = str(aioclient_mock.mock_calls[-1][1])
    assert "/profilo-energetico-services/0000000001/analysis/consumptions" in url


async def test_at_most_three_day_requests_at_a_time(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    await provider.async_fetch_consumption(supply)
    assert fake.max_in_flight == 3


async def test_a_complete_month_is_read_once(plen, freezer):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    first = await provider.async_fetch_consumption(supply)
    fake.calls.clear()

    # Same latest month: only the month in progress is read again.
    assert await provider.async_fetch_consumption(supply) == first
    assert fake.views_asked() == ["2"]  # only the current month

    # January: December is not complete yet, November comes from the cache.
    fake.calls.clear()
    freezer.move_to("2027-01-03 09:00:00+01:00")
    assert await provider.async_fetch_consumption(supply) == first
    assert fake.views_asked() == ["2", "2"]  # December (not complete yet), then January in progress


async def test_incomplete_month_falls_back_to_the_previous_one(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 10)
    fill(fake, 2026, 11, skip=(28,))

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption.period == "2026-10"
    assert fake.views_asked()[:2] == ["2", "2"]
    assert all(d.startswith("2026-10") for d in fake.day_requests())


async def test_no_complete_month_is_null_consumption(plen):
    # The real case: supply active from 1 October, a gap in October and
    # November not complete yet in early December.
    provider, supply, fake = plen
    fill(fake, 2026, 10, skip=(12,))
    fill(fake, 2026, 11, skip=(30,))

    assert await provider.async_fetch_consumption(supply) == NO_CONSUMPTION
    assert fake.views_asked() == ["2", "2", "2"]  # at most two months, no day views, then the current month


async def test_month_without_data_is_null_consumption(plen):
    provider, supply, fake = plen
    assert await provider.async_fetch_consumption(supply) == NO_CONSUMPTION


async def test_null_consumption_is_not_cached(plen):
    provider, supply, fake = plen
    await provider.async_fetch_consumption(supply)
    fill(fake, 2026, 11)
    assert (await provider.async_fetch_consumption(supply)).period == "2026-11"


async def test_clock_change_day_and_sunday_bands(plen, freezer):
    # 25 October 2026 has 25 hours and is a Sunday: the extra hour is F3.
    provider, supply, fake = plen
    freezer.move_to("2026-11-10 09:00:00+01:00")
    fill(fake, 2026, 10)

    consumption = await provider.async_fetch_consumption(supply)

    # October 2026: 22 working days, 5 Saturdays, 4 Sundays; 745 hours.
    assert consumption.value == 745.0
    assert consumption.tou == {"F1": 242.0, "F2": 190.0, "F3": 313.0}
    assert sum(consumption.tou.values()) == consumption.value


async def test_october_with_the_real_clock_change_day_has_bands(plen, freezer):
    # 25 October 2026 came with 21 values (see OCT_25): placed by their startTime,
    # the month gets its bands and they add up to the portal's total.
    provider, supply, fake = plen
    freezer.move_to("2026-11-10 09:00:00+01:00")
    fill(fake, 2026, 10)
    day = date(2026, 10, 25)
    fake.hourly[day] = OCT_25_VALUES  # the month view's total for the day: 3.91
    fake.views[("0", day)] = day_view_at(day, OCT_25)

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption.value == 723.91  # 30 days x 24 hours of 1 kWh + 3.91
    assert consumption.tou is not None
    assert sum(consumption.tou.values()) == pytest.approx(consumption.value)


async def test_spring_clock_change_and_holidays(plen, freezer):
    # March 2027: 28 March has 23 hours and is Easter Sunday, so 29 March is
    # Easter Monday (a holiday on a weekday).
    provider, supply, fake = plen
    freezer.move_to("2027-04-10 09:00:00+02:00")
    fill(fake, 2027, 3)

    consumption = await provider.async_fetch_consumption(supply)

    # March 2027: 23 working days but Easter Monday (29th) is F3; 4 Saturdays,
    # 4 Sundays; 743 hours.
    assert consumption.value == 743.0
    assert consumption.tou == {"F1": 22 * 11, "F2": 22 * 5 + 4 * 16, "F3": 743 - 22 * 16 - 4 * 16}
    assert sum(consumption.tou.values()) == consumption.value


async def test_december_holidays_are_f3(plen, freezer):
    provider, supply, fake = plen
    freezer.move_to("2027-01-10 09:00:00+01:00")
    fill(fake, 2026, 12)
    consumption = await provider.async_fetch_consumption(supply)
    # December 2026: 23 weekdays of which 8, 25 (Fri) are holidays -> 21
    # working days; 26 is a Saturday holiday (F3); 3 other Saturdays; 4 Sundays.
    assert consumption.tou == {"F1": 21 * 11, "F2": 21 * 5 + 3 * 16, "F3": 744 - 21 * 16 - 3 * 16}


@pytest.mark.parametrize(
    "broken",
    [
        "23",                            # one hour missing, no startTime
        "25",                            # one hour too many, no startTime
        [1.0] * 10 + [None] + [1.0] * 13,  # an hour without value
        None,                            # NO_DATA
        [1.0] * 23 + ["n/a"],            # not a number
    ],
)
async def test_a_day_that_does_not_add_up_drops_the_bands_only(plen, broken):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    day = date(2026, 11, 17)
    if isinstance(broken, str):
        fake.views[("0", day)] = day_view_without_times(day, [1.0] * int(broken))
    else:
        fake.views[("0", day)] = day_view(day, broken)

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption.value == 720.0
    assert consumption.period == "2026-11"
    assert consumption.tou is None and consumption.tou_share is None


@pytest.mark.parametrize("extra_rows", [[], [{"activityId": 3, "data": [{"consumption": 9.0}] * 24}]])
async def test_day_view_rows_without_activity_id(plen, extra_rows):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    for day in list(fake.hourly):
        view = day_view_without_activity(day, fake.hourly[day])
        # A row of an estimated category before the total must not be picked.
        view["consumptionList"] = extra_rows + view["consumptionList"]
        fake.views[("0", day)] = view
    consumption = await provider.async_fetch_consumption(supply)
    assert consumption.tou == {"F1": 231.0, "F2": 169.0, "F3": 320.0}


async def test_day_view_prefers_the_total_row(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    for day in list(fake.hourly):
        view = day_view(day, fake.hourly[day])
        view["consumptionList"].insert(0, {"data": [{"consumption": 9.0}] * len(fake.hourly[day])})
        fake.views[("0", day)] = view
    assert (await provider.async_fetch_consumption(supply)).tou == {"F1": 231.0, "F2": 169.0, "F3": 320.0}


async def test_month_view_reads_only_the_total_row(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    view = {"status": "DATA", "consumptionList": [
        {"data": [{"name": f"{d:02d}/11", "consumption": 24.0} for d in range(1, 31)]}]}
    fake.views[("2", date(2026, 11, 2))] = view
    assert await provider.async_fetch_consumption(supply) == NO_CONSUMPTION


async def test_bands_ignore_the_server_hour_labels(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    view = day_view(date(2026, 11, 17), [1.0] * 24)
    for item in view["consumptionList"][0]["data"]:
        item["startTime"] = 0
        item["name"] = "??"
    fake.views[("0", date(2026, 11, 17))] = view
    assert (await provider.async_fetch_consumption(supply)).tou is not None


async def test_month_without_bands_is_read_again_next_poll(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.views[("0", date(2026, 11, 17))] = day_view_without_times(date(2026, 11, 17), [1.0] * 23)
    first = await provider.async_fetch_consumption(supply)
    assert first.value == 720.0 and first.tou is None

    del fake.views[("0", date(2026, 11, 17))]
    fake.calls.clear()
    second = await provider.async_fetch_consumption(supply)
    assert second.tou == {"F1": 231.0, "F2": 169.0, "F3": 320.0}
    assert fake.views_asked() == ["2"] + ["0"] * 30 + ["2"]

    fake.calls.clear()
    assert await provider.async_fetch_consumption(supply) == second
    assert fake.views_asked() == ["2"]  # only the current month


async def test_old_month_whose_bands_never_add_up_is_cached(plen, freezer):
    # A clock-change-like broken day that never gets fixed: re-read while the
    # month is recent (up to 7 days after its end), cached afterwards.
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.views[("0", date(2026, 11, 17))] = day_view_without_times(date(2026, 11, 17), [1.0] * 23)

    freezer.move_to("2026-12-07 23:30:00+01:00")  # 30 November + 7 days
    await provider.async_fetch_consumption(supply)
    fake.calls.clear()
    await provider.async_fetch_consumption(supply)
    assert fake.views_asked() == ["2"] + ["0"] * 30 + ["2"]

    freezer.move_to("2026-12-08 00:30:00+01:00")
    first = await provider.async_fetch_consumption(supply)
    assert first.value == 720.0 and first.tou is None and first.tou_share is None
    fake.calls.clear()
    assert await provider.async_fetch_consumption(supply) == first
    assert fake.views_asked() == ["2"]  # only the current month


async def test_bands_differing_from_the_month_total_are_kept_and_logged(plen, caplog):
    caplog.set_level(logging.DEBUG)
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    fake.hourly[date(2026, 11, 3)] = [11.0] * 24  # month view says 264 for that day
    fake.views[("0", date(2026, 11, 3))] = day_view(date(2026, 11, 3), [1.0] * 24)

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption.value == 960.0
    assert sum(consumption.tou.values()) == 720.0
    assert "bands differ from the month total" in caplog.text


async def test_rounding_of_bands_and_shares(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11, kwh=0.1234567)
    consumption = await provider.async_fetch_consumption(supply)
    assert consumption.tou == {"F1": 28.518, "F2": 20.864, "F3": 39.506}
    assert consumption.tou_share == {"F1": 32.1, "F2": 23.5, "F3": 44.4}
    assert consumption.value == round(sum(round(0.1234567 * 24, 3) for _ in range(30)), 3)


async def test_zero_consumption_has_bands_but_no_shares(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11, kwh=0.0)
    consumption = await provider.async_fetch_consumption(supply)
    assert consumption.value == 0.0
    assert consumption.tou == {"F1": 0.0, "F2": 0.0, "F3": 0.0}
    assert consumption.tou_share is None


async def test_failed_day_request_is_provider_error_and_not_cached(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    original = fake._consumptions

    async def failing(body):
        if body["type"] == "0" and body["endTime"].startswith("2026-11-09"):
            raise ClientConnectionError()
        return await original(body)

    fake._consumptions = failing
    with pytest.raises(ProviderError):
        await provider.async_fetch_consumption(supply)

    fake._consumptions = original
    assert (await provider.async_fetch_consumption(supply)).tou is not None


async def test_supply_without_analysis_ids_is_provider_error(hass, aioclient_mock, freezer):
    freezer.move_to("2026-12-05 09:00:00+01:00")
    fake = install(aioclient_mock)
    fake.profile = [400]
    provider = make_provider(hass, STORED)
    [supply] = await provider.async_list_supplies()
    with pytest.raises(ProviderError):
        await provider.async_fetch_consumption(supply)
    assert fake.count("consumptions") == 0


async def test_session_refused_during_consumption_is_auth_error(plen):
    provider, supply, fake = plen
    fill(fake, 2026, 11)
    original = fake._consumptions
    fake.jwt = [gigya_error(403005)]

    async def expired(body):
        return 406

    fake._consumptions = expired
    with pytest.raises(ProviderAuthError):
        await provider.async_fetch_consumption(supply)
    fake._consumptions = original


# --- gas -----------------------------------------------------------------------------


@pytest.fixture
async def gas(hass, aioclient_mock, freezer):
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


async def test_gas_is_the_last_month_with_a_reading(gas):
    provider, supply, fake = gas
    fake.gas_months = {(2026, 9): 12.0, (2026, 10): 31.5}

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption == Consumption(31.5, "Smc", "2026-10", Granularity.MONTH)
    [body] = [b for k, b in fake.calls if k == "consumptions"]
    assert body == {"clientCode": "0000000000", "contractId": "3000000001", "houseId": "4000000002",
                    "startTime": "2026-01-01T00:00:00.000Z", "endTime": "2026-12-31T23:00:00.000Z", "type": "3"}


async def test_gas_in_january_reads_the_previous_year(gas, freezer):
    provider, supply, fake = gas
    freezer.move_to("2027-01-10 09:00:00+01:00")
    fake.gas_months = {(2026, 12): 40.0}
    consumption = await provider.async_fetch_consumption(supply)
    assert (consumption.value, consumption.period) == (40.0, "2026-12")
    assert len([b for k, b in fake.calls if k == "consumptions"]) == 2


@pytest.mark.parametrize("start", [1e20, float("inf"), -1, "x"])
async def test_gas_absurd_month_start_is_ignored(gas, start):
    provider, supply, fake = gas
    fake.gas_months = {(2026, 10): 31.5}
    view = gas_year_view(2026, fake.gas_months)
    view["additionalData"].append({"name": "?", "startTime": start, "consumption": 99.0})
    fake.views[("3", date(2026, 1, 1))] = view
    consumption = await provider.async_fetch_consumption(supply)
    assert (consumption.value, consumption.period) == (31.5, "2026-10")


async def test_gas_has_no_month_to_date(gas):
    provider, supply, fake = gas
    fake.gas_months = {(2026, 11): 30.0}
    fake.hourly[date(2026, 12, 1)] = [1.0] * 24

    consumption = await provider.async_fetch_consumption(supply)

    assert consumption.to_date is None
    assert fake.views_asked() == ["3"]  # the year view only, no month view


async def test_gas_without_readings_is_null(gas):
    provider, supply, fake = gas
    assert await provider.async_fetch_consumption(supply) == Consumption(None, "Smc", None, Granularity.MONTH)


# --- bill ----------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [[], {}, 204, {"bollette": []}, b"", b" "])
async def test_no_bill_yet_is_unknown(plen, aioclient_mock, answer):
    provider, supply, fake = plen
    fake.bills = [answer]
    bill = await provider.async_fetch_bill(supply)
    assert (bill.amount, bill.currency, bill.issue_date, bill.due_date, bill.status) == (
        None, "EUR", None, None, BillStatus.UNKNOWN)
    url = str(aioclient_mock.mock_calls[-1][1])
    assert "/serviceDAp/c360/api/conti/0000000001/bollette" in url


def bill_list(**changes):
    """The real bill list shape (anonymous values), with the first bill changed."""
    data = load("bills.json")
    data["bollette"][0].update(changes)
    return data


async def test_the_bill_is_mapped_from_the_list(plen):
    # Shape of the real list (2026-12-15): importo is the bill's total, as on the PDF.
    provider, supply, fake = plen
    fake.bills = [load("bills.json")]
    bill = await provider.async_fetch_bill(supply)
    # Paid by direct debit, due on the 30th: the debit is still to come.
    assert bill == Bill(62.4, "EUR", date(2026, 12, 4), date(2026, 12, 30), BillStatus.SCHEDULED,
                        next=NextBill(None, date(2027, 2, 1)))


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({}, BillStatus.SCHEDULED),
        ({"scadenza": "05/12/2026"}, BillStatus.PAID),  # the debit is due today
        ({"scadenza": "04/12/2026"}, BillStatus.PAID),
        ({"metodoPagamento": "BOLLETTINO_POSTALE"}, BillStatus.PAID),
        ({"metodoPagamento": None}, BillStatus.PAID),
        ({"statoPagamento": "PAGATA", "importoPagare": "62.4", "metodoPagamento": None}, BillStatus.PAID),
        ({"statoPagamento": "DA_PAGARE", "importoPagare": "62.4", "scadenza": None}, BillStatus.UNPAID),
        ({"statoPagamento": "DA_PAGARE", "importoPagare": "62.4"}, BillStatus.UNPAID),
        ({"statoPagamento": None, "importoPagare": "62.4", "scadenza": "04/12/2026"}, BillStatus.OVERDUE),
        ({"statoPagamento": "ALTRO", "importoPagare": "0.0"}, BillStatus.UNKNOWN),
        ({"statoPagamento": "ALTRO", "importoPagare": None}, BillStatus.UNKNOWN),
    ],
)
async def test_bill_status(plen, changes, status):
    # Today is 5 December 2026: a due date of 4 December is past.
    provider, supply, fake = plen
    fake.bills = [bill_list(**changes)]
    assert (await provider.async_fetch_bill(supply)).status is status


async def test_the_latest_bill_is_used(plen):
    provider, supply, fake = plen
    data = load("bills.json")
    older = {**data["bollette"][0], "emissione": "04/10/2026", "importo": 30.0}
    data["bollette"] = [older, data["bollette"][0], {"emissione": None, "importo": 1.0}, "odd"]
    fake.bills = [data]
    bill = await provider.async_fetch_bill(supply)
    assert (bill.amount, bill.issue_date) == (62.4, date(2026, 12, 4))


async def test_unreadable_fields_are_empty(plen):
    provider, supply, fake = plen
    data = bill_list(importo="n/a", emissione="2026-12-04", scadenza=None)
    data["prossimaBolletta"] = {"emissionePrevista": ""}
    fake.bills = [data]
    bill = await provider.async_fetch_bill(supply)
    assert (bill.amount, bill.issue_date, bill.due_date, bill.next) == (None, None, None, None)


async def test_next_bill_without_any_bill_yet(plen):
    provider, supply, fake = plen
    data = load("bills.json")
    data["bollette"] = []
    fake.bills = [data]
    bill = await provider.async_fetch_bill(supply)
    assert bill == Bill(None, "EUR", None, None, BillStatus.UNKNOWN, next=NextBill(None, date(2027, 2, 1)))


# --- logs ----------------------------------------------------------------------------


async def test_consumption_and_bill_logs_have_no_ids(plen, caplog):
    caplog.set_level(logging.DEBUG)
    provider, supply, fake = plen
    fill(fake, 2026, 11, skip=(4,))
    fill(fake, 2026, 10)
    fake.hourly[date(2026, 10, 3)] = [9.0] * 24
    fake.views[("0", date(2026, 10, 3))] = day_view(date(2026, 10, 3), [1.0] * 24)
    fake.bills = [bill_list(statoPagamento="ALTRO", importoPagare=None)]
    await provider.async_fetch_consumption(supply)
    await provider.async_fetch_bill(supply)
    dumped = caplog.text + json.dumps([r.args for r in caplog.records], default=str)
    for secret in PLENITUDE_FIXTURE_SECRETS:
        assert secret not in dumped, secret
