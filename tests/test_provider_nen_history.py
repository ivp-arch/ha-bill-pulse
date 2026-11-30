"""NeN provider adapter: consumption history for the Energy dashboard statistics."""

import logging
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from custom_components.bill_pulse.models import Granularity, Reading, Utility
from custom_components.bill_pulse.providers.base import ProviderAuthError, ProviderError

from .nen_helpers import API, install_fake_cognito, load, make_provider, mock_backend

ROME = ZoneInfo("Europe/Rome")
NOW = "2026-11-29 12:00:00+00:00"
CONSUMPTIONS = f"{API}/consumptions/b2c/global-consumptions"
LOGGER = "custom_components.bill_pulse.providers.nen"


def midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, ROME)


def summary(readings: list[Reading]) -> list[tuple[date, float]]:
    return [(r.start.astimezone(ROME).date(), r.value) for r in readings]


def consumption_calls(aioclient_mock) -> int:
    return sum(1 for _, url, _, _ in aioclient_mock.mock_calls if url.path.endswith("/global-consumptions"))


def g2(*entries) -> dict:
    return {"consumptions": {"g2": {"data": list(entries)}, "pastMonths": []}}


def day(period, value, missing=False, partial=False) -> dict:
    return {"period": period, "value": value, "isMissing": missing, "isPartial": partial}


def months(*entries) -> dict:
    return {"consumptions": {"g2": {"data": []}, "pastMonths": list(entries)}}


async def setup(hass, aioclient_mock, monkeypatch, freezer, ee=None, ga=None):
    """Provider with its supplies listed; `ee`/`ga` replace the consumption responses."""
    freezer.move_to(NOW)
    install_fake_cognito(monkeypatch)
    if ee is not None:
        aioclient_mock.get(f"{CONSUMPTIONS}?supplyId=sup-ee-1", json=ee)
    if ga is not None:
        aioclient_mock.get(f"{CONSUMPTIONS}?supplyId=sup-ga-1", json=ga)
    mock_backend(aioclient_mock)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    return provider, supplies


# --- electricity ----------------------------------------------------------------------


async def test_electricity_history_is_the_final_g2_days(hass, aioclient_mock, monkeypatch, freezer):
    # Both supplies of the fixture are closed: history works the same.
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer)
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)

    # 2025-12-01 is missing; the 0 of 2025-11-30 is a real value.
    assert summary(readings) == [(date(2025, 11, 29), 7.2), (date(2025, 11, 30), 0.0)]
    assert all(r.start == midnight(r.start.astimezone(ROME).date()) for r in readings)
    assert {r.granularity for r in readings} == {Granularity.DAY}


async def test_dirty_partial_and_unparseable_days_dropped(hass, aioclient_mock, monkeypatch, freezer):
    # Review Focus 5.
    ee = g2(
        day("2026-01-01", "1,5"),
        day("2026-01-02", "2", partial=True),
        day("2026-01-03", None, missing=True),
        day("2026-01-04", "-1"),
        day("2026-01-05", "nan"),
        day("2026-01-06", None),
        day("2026-01-07", ""),
        day("07/01/2026", "3"),
        day("Jan, 2026", "3"),
        day(None, "3"),
        day("2026-01-08T00:00:00", "3"),
        "not a dict",
        day("2026-01-09", True),
        day("2026-01-10", "4"),
    )
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=ee)
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert summary(readings) == [(date(2026, 1, 1), 1.5), (date(2026, 1, 10), 4.0)]


async def test_same_day_duplicates_grouped(hass, aioclient_mock, monkeypatch, freezer):
    ee = g2(
        day("2026-02-01", "1"), day("2026-02-01", 1.0),  # identical: one reading
        day("2026-02-02", "1"), day("2026-02-02", "2"),  # conflicting: dropped
        day("2026-02-03", "1"), day("2026-02-03", "1", partial=True),  # one partial: dropped
        day("2026-02-04", "5"),
    )
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=ee)
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert summary(readings) == [(date(2026, 2, 1), 1.0), (date(2026, 2, 4), 5.0)]


async def test_days_sorted_and_today_excluded(hass, aioclient_mock, monkeypatch, freezer):
    ee = g2(day("2026-11-29", "9"), day("2026-11-28", "2"), day("2026-11-27", "1"))
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=ee)
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    # Today (Rome) is not over: never final, even if the portal says so.
    assert summary(readings) == [(date(2026, 11, 27), 1.0), (date(2026, 11, 28), 2.0)]


async def test_clock_change_days_start_at_local_midnight(hass, aioclient_mock, monkeypatch, freezer):
    # Review Focus 2: midnight before the change keeps the offset of that midnight.
    ee = g2(day("2026-03-29", "20"), day("2026-10-25", "25"))
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=ee)
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert [r.start.astimezone(UTC) for r in readings] == [
        datetime(2026, 3, 28, 23, tzinfo=UTC),  # CET
        datetime(2026, 10, 24, 22, tzinfo=UTC),  # CEST
    ]


async def test_history_resumes_after_the_last_written_hour(hass, aioclient_mock, monkeypatch, freezer):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer)
    after = midnight(date(2025, 11, 29)).astimezone(UTC)
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], after)
    assert summary(readings) == [(date(2025, 11, 30), 0.0)]


async def test_reuses_the_response_read_for_consumption(hass, aioclient_mock, monkeypatch, freezer):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer)
    for supply in supplies.values():
        await provider.async_fetch_consumption(supply)
    before = consumption_calls(aioclient_mock)
    ee = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    ga = await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert consumption_calls(aioclient_mock) == before
    assert len(ee) == 2 and len(ga) == 1


async def test_one_request_per_call_without_a_cached_response(hass, aioclient_mock, monkeypatch, freezer):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer)
    await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert consumption_calls(aioclient_mock) == 1


async def test_cache_reset_by_the_next_update(hass, aioclient_mock, monkeypatch, freezer):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer)
    await provider.async_fetch_consumption(supplies[Utility.ELECTRICITY])
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert consumption_calls(aioclient_mock) == 2


async def test_request_errors_are_provider_errors(hass, aioclient_mock, monkeypatch, freezer):
    freezer.move_to(NOW)
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock, fail_ee_consumption=True)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    with pytest.raises(ProviderError) as err:
        await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert not isinstance(err.value, ProviderAuthError)


@pytest.mark.parametrize("body", [[], {"consumptions": []}, {"consumptions": {"g2": [], "pastMonths": {}}},
                                  {"consumptions": {"g2": {"data": {}}}}, {}])
async def test_odd_shapes_give_no_readings(hass, aioclient_mock, monkeypatch, freezer, body):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=body, ga=body)
    assert await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None) == []
    assert await provider.async_fetch_history(supplies[Utility.GAS], None) == []


async def test_non_object_response_is_an_error(hass, aioclient_mock, monkeypatch, freezer):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=["x"])
    with pytest.raises(ProviderError):
        await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)


# --- gas ------------------------------------------------------------------------------


async def test_gas_history_is_the_real_closed_months(hass, aioclient_mock, monkeypatch, freezer):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer)
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    # Dec 2025 is only estimated: never imported.
    assert summary(readings) == [(date(2025, 11, 1), 10.5)]
    assert readings[0].start == midnight(date(2025, 11, 1))
    assert readings[0].granularity is Granularity.MONTH


async def test_gas_dirty_open_and_unparseable_months_dropped(hass, aioclient_mock, monkeypatch, freezer):
    ga = months(
        {"period": "Mar, 2026", "realConsumption": "4,5"},
        {"period": "Apr, 2026", "realConsumption": "-2"},
        {"period": "May, 2026", "realConsumption": "abc"},
        {"period": "Jun, 2026", "realConsumption": "0"},
        {"period": "Giugno", "realConsumption": "3"},
        {"period": "Jul, 2026", "realConsumption": "nan"},
        {"period": "Aug, 2026", "realConsumption": "3", "estimatedConsumption": "4"},
        {"period": "Oct, 2026", "realConsumption": "6"},
        {"period": "Oct, 2026", "realConsumption": "7"},  # conflicting: dropped
        {"period": "Sep, 2026", "realConsumption": "5"},
        {"period": "Sep, 2026", "realConsumption": "5,0"},  # identical: one
        {"period": "Nov, 2026", "realConsumption": "8"},  # current month: not closed
        "not a dict",
    )
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ga=ga)
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert summary(readings) == [
        (date(2026, 3, 1), 4.5), (date(2026, 6, 1), 0.0), (date(2026, 8, 1), 3.0), (date(2026, 9, 1), 5.0)]


async def test_gas_month_starts_at_local_midnight_and_resumes_after(hass, aioclient_mock, monkeypatch, freezer):
    ga = months({"period": "Oct, 2026", "realConsumption": "6"}, {"period": "Sep, 2026", "realConsumption": "5"})
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ga=ga)
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert [r.start.astimezone(UTC) for r in readings] == [
        datetime(2026, 8, 31, 22, tzinfo=UTC), datetime(2026, 9, 30, 22, tzinfo=UTC)]
    after = readings[0].start.astimezone(UTC)
    assert summary(await provider.async_fetch_history(supplies[Utility.GAS], after)) == [(date(2026, 10, 1), 6.0)]


async def test_supply_without_supply_id_is_an_error(hass, aioclient_mock, monkeypatch, freezer):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer)
    supply = supplies[Utility.GAS]
    supply.private_ref["supply_id"] = None
    with pytest.raises(ProviderError):
        await provider.async_fetch_history(supply, None)


# --- contract price ---------------------------------------------------------------------


async def test_failed_subscription_detail_keeps_the_contract_fresh(hass, aioclient_mock, monkeypatch, freezer):
    # The contract is still returned (offer, instalment, end date stay fresh);
    # the importer learns from price_readable that None is not a removed price.
    freezer.move_to(NOW)
    install_fake_cognito(monkeypatch)
    aioclient_mock.get(f"{API}/miaproxy-auth/users/subscription-detail", status=500)
    mock_backend(aioclient_mock)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    ee = supplies[Utility.ELECTRICITY]
    assert provider.price_readable(ee)
    contract = await provider.async_fetch_contract(ee)
    assert contract.unit_price is None
    assert (contract.offer_name, contract.monthly_installment, contract.end_date) == (
        "NeN Special Test", 98.55, date(2025, 12, 1))
    assert not provider.price_readable(ee)
    assert provider.price_readable(supplies[Utility.GAS])  # only the supply whose read failed


async def test_failed_profile_details_keeps_the_contract_fresh(hass, aioclient_mock, monkeypatch, freezer):
    # Without the profile the subscription codes are unknown, so is the price.
    freezer.move_to(NOW)
    install_fake_cognito(monkeypatch)
    aioclient_mock.get(f"{API}/profile/details", status=500)
    mock_backend(aioclient_mock)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    contract = await provider.async_fetch_contract(supplies[Utility.GAS])
    assert contract.unit_price is None and contract.offer_name == "NeN Gas Test"
    assert not provider.price_readable(supplies[Utility.GAS])


async def test_detail_auth_error_still_propagates(hass, aioclient_mock, monkeypatch, freezer):
    freezer.move_to(NOW)
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}

    async def rejected_detail(*args, **kwargs):
        raise ProviderAuthError("rejected")

    real_get = provider._get

    async def get(path, **kwargs):
        if "subscription-detail" in path:
            return await rejected_detail()
        return await real_get(path, **kwargs)

    monkeypatch.setattr(provider, "_get", get)
    with pytest.raises(ProviderAuthError):
        await provider.async_fetch_contract(supplies[Utility.ELECTRICITY])


async def test_subscription_without_code_or_price_has_no_price(hass, aioclient_mock, monkeypatch, freezer):
    # Read successfully but no price given: a real "no price".
    freezer.move_to(NOW)
    install_fake_cognito(monkeypatch)
    aioclient_mock.get(f"{API}/profile/details", json={"subscriptions": [{"id": "sub-ee-1", "code": "OPP-EE-1"}]})
    aioclient_mock.get(f"{API}/miaproxy-auth/users/subscription-detail", json={"productVersion": {}})
    mock_backend(aioclient_mock)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    assert (await provider.async_fetch_contract(supplies[Utility.ELECTRICITY])).unit_price is None
    assert (await provider.async_fetch_contract(supplies[Utility.GAS])).unit_price is None
    assert provider.price_readable(supplies[Utility.ELECTRICITY]) and provider.price_readable(supplies[Utility.GAS])


async def test_profile_back_after_failure_reads_the_price(hass, aioclient_mock, monkeypatch, freezer):
    freezer.move_to(NOW)
    install_fake_cognito(monkeypatch)
    failing = [True]

    async def profile(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse,
        )

        if failing[0]:
            return AiohttpClientMockResponse(method, url, status=500)
        return AiohttpClientMockResponse(method, url, json=load("profile_details.json"))

    aioclient_mock.get(f"{API}/profile/details", side_effect=profile)
    mock_backend(aioclient_mock)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    await provider.async_fetch_contract(supplies[Utility.ELECTRICITY])
    assert not provider.price_readable(supplies[Utility.ELECTRICITY])
    failing[0] = False
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    assert provider.price_readable(supplies[Utility.ELECTRICITY])  # reset by the next update
    assert (await provider.async_fetch_contract(supplies[Utility.ELECTRICITY])).unit_price == 0.4265
    assert provider.price_readable(supplies[Utility.ELECTRICITY])



async def test_unreadable_daily_labels_logged_once(hass, aioclient_mock, monkeypatch, freezer, caplog):
    ee = g2(day("29/11/2025", "7,2"), day("Nov 30", "1"), "not a dict")
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=ee)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None) == []
    lines = [r for r in caplog.records if "labels not readable" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.DEBUG
    assert not any(text in lines[0].getMessage() for text in ("29/11", "7,2", "sub-ee-1", "sup-ee-1"))


@pytest.mark.parametrize("ee", [g2(day("2025-11-29", "7,2"), day("29/11/2025", "1")), g2()])
async def test_no_label_log_when_some_parse_or_none_given(hass, aioclient_mock, monkeypatch, freezer, caplog, ee):
    provider, supplies = await setup(hass, aioclient_mock, monkeypatch, freezer, ee=ee)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert "labels not readable" not in caplog.text
