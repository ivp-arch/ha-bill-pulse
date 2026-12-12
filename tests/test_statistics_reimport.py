"""Rewriting the statistics from a day on (reimport_statistics service)."""

from datetime import date, timedelta

import pytest
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.bill_pulse.const import DOMAIN
from custom_components.bill_pulse.providers.base import ProviderError
from custom_components.bill_pulse.statistics import StatisticsImporter

from .conftest import FAKE_DATA
from .test_statistics_import import (
    EE_C,
    EE_K,
    GA_C,
    HistoryProvider,
    at,
    hours,
    make,
    rows,
    run,
)
from .test_statistics_import import registered_history  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def mock_recorder_before_hass(async_test_recorder):
    """Prepare the recorder database before `hass`."""


def gap(values: list[float], missing: int):
    """Hourly readings from hour 0 without `missing`."""
    return [r for i, r in enumerate(hours(0, values)) if i != missing]


async def reimport(hass, entry, coordinator, start, importer=None):
    importer = importer or StatisticsImporter(hass, entry)
    result = await importer.async_reimport(coordinator, start)
    await async_wait_recording_done(hass)
    return result


def continuous(found):
    """Each sum is the previous one plus the hour's state, never decreasing."""
    total = found[0][2] - found[0][1]
    for _, state, s in found:
        assert state >= 0
        assert s == pytest.approx(total + state)
        total = s
    return True


async def test_a_missing_hour_is_filled_and_later_sums_follow(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": gap([1, 2, 3, 4, 5], missing=2)}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)
    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 2, 3), (at(3), 4, 7), (at(4), 5, 12)]

    provider.history = {"ee1": hours(0, [1, 2, 3, 4, 5])}
    result = await reimport(hass, entry, coordinator, at(1))

    assert await rows(hass, EE_C) == [(at(i), i + 1, s) for i, s in enumerate([1, 3, 6, 10, 15])]
    cost = await rows(hass, EE_K)
    assert [r[0] for r in cost] == [at(i) for i in range(5)]
    assert cost[2][1] == pytest.approx(0.72)
    assert cost[-1][2] == pytest.approx(15 * 0.24)
    assert continuous(cost)
    assert result[EE_C] == {"result": "rewritten", "hours": 4, "changed_hours": 1, "change": 3.0}


async def test_unchanged_hours_keep_their_cost_and_price_history(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1, 1])}
    entry, coordinator = await make(hass, provider)
    importer = await run(hass, entry, coordinator)
    provider.contract_price = 0.5
    provider.history = {"ee1": gap([1, 1, 1, 1], missing=2)}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator, importer)
    assert [r[1] for r in await rows(hass, EE_K)] == [0.2, 0.2, 0.5]

    provider.history = {"ee1": hours(0, [1, 1, 1, 1])}
    await reimport(hass, entry, coordinator, at(0), importer)

    cost = await rows(hass, EE_K)
    assert [(r[0], r[1]) for r in cost] == [(at(0), 0.2), (at(1), 0.2), (at(2), 0.5), (at(3), 0.5)]
    assert continuous(cost)


async def test_hours_not_returned_again_are_kept(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": gap([1, 2, 3, 4, 5], missing=2)}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    # The portal now gives only the missing hour.
    provider.history = {"ee1": hours(2, [3])}
    await reimport(hass, entry, coordinator, at(0))

    assert await rows(hass, EE_C) == [(at(i), i + 1, s) for i, s in enumerate([1, 3, 6, 10, 15])]
    assert continuous(await rows(hass, EE_K))


async def test_a_failed_read_writes_nothing(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": gap([1, 2, 3, 4], missing=1), "ga1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)
    before = await rows(hass, EE_C), await rows(hass, EE_K)

    provider.history = {"ee1": ProviderError("down"), "ga1": hours(0, [1, 2])}
    result = await reimport(hass, entry, coordinator, at(0))

    assert (await rows(hass, EE_C), await rows(hass, EE_K)) == before
    assert result[EE_C] == {"result": "failed"}
    assert result[GA_C]["result"] == "rewritten"
    assert await rows(hass, GA_C) == [(at(0), 1, 1), (at(1), 2, 3)]


class PagedProvider(HistoryProvider):
    """Gives at most two hours after `after` per call, as a provider with a request budget."""

    async def async_fetch_history(self, supply, after):
        found = await super().async_fetch_history(supply, after)
        return [r for r in found if after is None or r.start > after][:2]


async def test_history_is_read_in_as_many_calls_as_needed(recorder_mock, hass):
    provider = PagedProvider()
    provider.history = {"ee1": gap([1, 1, 1, 1, 1, 1, 1], missing=1)}
    entry, coordinator = await make(hass, provider)
    for _ in range(4):
        await run(hass, entry, coordinator)
    assert len(await rows(hass, EE_C)) == 6

    # Every value changed: hours on the later pages must be read too.
    provider.history = {"ee1": hours(0, [2, 2, 2, 2, 2, 2, 2])}
    provider.calls.clear()
    await reimport(hass, entry, coordinator, at(0))

    assert await rows(hass, EE_C) == [(at(i), 2, 2 * (i + 1)) for i in range(7)]
    assert len([c for c in provider.calls if c[0] == "ee1"]) == 5  # 4 pages and an empty one
    assert [c[1] for c in provider.calls if c[0] == "ee1"][0] == at(-1)


async def test_rows_before_the_start_are_untouched(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": hours(0, [1, 2, 3])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    # A different value before the start must not be written.
    provider.history = {"ee1": hours(0, [9, 2, 3, 4])}
    await reimport(hass, entry, coordinator, at(1))

    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 2, 3), (at(2), 3, 6), (at(3), 4, 10)]


async def test_regular_import_continues_after_a_reimport(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": gap([1, 2, 3, 4], missing=1)}
    entry, coordinator = await make(hass, provider)
    importer = await run(hass, entry, coordinator)

    provider.history = {"ee1": hours(0, [1, 2, 3, 4])}
    await reimport(hass, entry, coordinator, at(0), importer)
    provider.history = {"ee1": hours(0, [1, 2, 3, 4, 5])}
    await run(hass, entry, coordinator, importer)

    found = await rows(hass, EE_C)
    assert found[-1] == (at(4), 5, 15)
    assert continuous(found)
    assert continuous(await rows(hass, EE_K))


async def test_no_cost_series_is_left_to_the_first_price_rule(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = None
    provider.history = {"ee1": gap([1, 2, 3], missing=1)}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    provider.history = {"ee1": hours(0, [1, 2, 3])}
    await reimport(hass, entry, coordinator, at(0))

    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 2, 3), (at(2), 3, 6)]
    assert await rows(hass, EE_K) == []


# --- service -----------------------------------------------------------------------------


async def setup_entry(hass, registered):
    await hass.config.async_set_time_zone("Europe/Rome")
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    return entry


async def test_service_rewrites_and_reports(recorder_mock, hass, registered_history):  # noqa: F811
    registered_history.shared_history = {"ee1": gap([1, 2, 3], missing=1)}
    entry = await setup_entry(hass, registered_history)
    assert len(await rows(hass, EE_C)) == 2

    registered_history.shared_history["ee1"] = hours(0, [1, 2, 3])
    # at(0) is 1 November 2026, 01:00 in Rome: the day starts before it.
    response = await hass.services.async_call(
        DOMAIN, "reimport_statistics",
        {"config_entry_id": entry.entry_id, "start_date": "2026-11-01"},
        blocking=True, return_response=True,
    )
    await async_wait_recording_done(hass)

    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 2, 3), (at(2), 3, 6)]
    assert response[EE_C]["changed_hours"] == 1


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"config_entry_id": "missing", "start_date": "2026-11-01"}, "entry_not_loaded"),
        ({"start_date": "2999-01-01"}, "start_in_future"),
    ],
)
async def test_service_validation(recorder_mock, hass, registered_history, data, key):  # noqa: F811
    registered_history.shared_history = {"ee1": hours(0, [1])}
    entry = await setup_entry(hass, registered_history)
    data = {"config_entry_id": entry.entry_id, **data}
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "reimport_statistics", data, blocking=True, return_response=True)
    assert err.value.translation_key == key


async def test_service_refuses_an_entry_of_another_integration(recorder_mock, hass, registered_history):  # noqa: F811
    registered_history.shared_history = {"ee1": hours(0, [1])}
    await setup_entry(hass, registered_history)
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "reimport_statistics",
            {"config_entry_id": other.entry_id, "start_date": "2026-11-01"},
            blocking=True, return_response=True,
        )


def test_start_day_helper():
    # Guard against a silent change of the fixtures this file relies on.
    assert at(0).date() == date(2026, 11, 1) and at(1) - at(0) == timedelta(hours=1)
