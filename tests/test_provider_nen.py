"""NeN provider adapter."""

from datetime import date

import pytest
from aiohttp import ClientConnectionError
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.bill_pulse.models import BillStatus, Granularity, SupplyStatus, Utility
from custom_components.bill_pulse.providers import PROVIDERS
from custom_components.bill_pulse.providers.base import ProviderAuthError, ProviderError
from custom_components.bill_pulse.providers.nen import NenProvider, _month_period, parse_number

from .nen_helpers import API, install_fake_cognito, load, make_provider, mock_backend, rejected


@pytest.mark.parametrize("raw,expected", [("0,13943", 0.13943), (0, 0.0), ("", None),
                                          (None, None), ("abc", None), ("12.5", 12.5)])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


def test_registered():
    assert PROVIDERS["nen"] is NenProvider


@pytest.fixture
async def nen(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock)
    return make_provider(hass)


async def supplies_by_utility(provider):
    return {s.utility: s for s in await provider.async_list_supplies()}


async def test_validate_returns_normalized_username(nen):
    assert await nen.async_validate() == "test@example.com"


async def test_lists_closed_supplies(nen):
    supplies = await nen.async_list_supplies()
    assert [(s.utility, s.status) for s in supplies] == [
        (Utility.ELECTRICITY, SupplyStatus.CLOSED), (Utility.GAS, SupplyStatus.CLOSED)]
    assert [s.label for s in supplies] == ["NeN Electricity", "NeN Gas"]
    assert [s.key for s in supplies] == ["sub-ee-1", "sub-ga-1"]


async def test_two_homes_same_utility_get_distinct_labels(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock, home_contexts="home_contexts_two_homes.json")
    supplies = await make_provider(hass).async_list_supplies()
    assert [s.label for s in supplies] == ["NeN Electricity", "NeN Electricity 2"]
    assert [s.status for s in supplies] == [SupplyStatus.ACTIVE, SupplyStatus.ACTIVE]


async def test_daily_consumption_from_2g_keeps_zero(nen):
    ee = (await supplies_by_utility(nen))[Utility.ELECTRICITY]
    c = await nen.async_fetch_consumption(ee)
    assert (c.granularity, c.unit, c.value, c.period) == (Granularity.DAY, "kWh", 0.0, "2025-11-30")
    assert c.tou is None


async def test_monthly_gas_fallback(nen):
    ga = (await supplies_by_utility(nen))[Utility.GAS]
    c = await nen.async_fetch_consumption(ga)
    assert (c.granularity, c.unit, c.value, c.period) == (Granularity.MONTH, "m³", 12.21, "2025-12")


def test_month_period_is_iso():
    assert _month_period("Dec, 2025") == "2025-12"
    assert _month_period("Jan, 2026") == "2026-01"


def test_month_period_unparsable_label_helper():
    assert _month_period("Dicembre") is None
    assert _month_period(None) is None
    assert _month_period("Dec, 25") is None


async def test_month_period_unparsable_is_none(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock, ga_consumptions="consumptions_ga_months_bad_label.json")
    provider = make_provider(hass)
    ga = (await supplies_by_utility(provider))[Utility.GAS]
    c = await provider.async_fetch_consumption(ga)
    assert (c.period, c.value) == (None, 12.21)


async def test_installment_includes_discount(nen):
    ga = (await supplies_by_utility(nen))[Utility.GAS]
    contract = await nen.async_fetch_contract(ga)
    assert contract.monthly_installment == 27.19
    assert contract.end_date == date(2025, 12, 1)
    assert contract.offer_name == "NeN Gas Test"
    assert contract.unit_price == 0.4265
    assert contract.fixed_fee_monthly is None


async def test_annual_cap_from_consumption_already_read(nen):
    ee = (await supplies_by_utility(nen))[Utility.ELECTRICITY]
    assert (await nen.async_fetch_contract(ee)).annual_cap is None
    await nen.async_fetch_consumption(ee)
    contract = await nen.async_fetch_contract(ee)
    assert contract.annual_cap == 2700.0
    assert contract.monthly_installment == 98.55


async def test_contract_unit_follows_the_utility(nen):
    supplies = await supplies_by_utility(nen)
    assert (await nen.async_fetch_contract(supplies[Utility.ELECTRICITY])).unit == "kWh"
    assert (await nen.async_fetch_contract(supplies[Utility.GAS])).unit == "m³"


async def test_zero_annual_cap_means_no_cap(nen):
    # NeN sends maxConsumption 0 for gas, which has no annual cap.
    ga = (await supplies_by_utility(nen))[Utility.GAS]
    await nen.async_fetch_consumption(ga)
    assert (await nen.async_fetch_contract(ga)).annual_cap is None


async def test_bill_pay_ok_is_paid(nen):
    ga = (await supplies_by_utility(nen))[Utility.GAS]
    bill = await nen.async_fetch_bill(ga)
    assert (bill.status, bill.amount, bill.currency) == (BillStatus.PAID, 84.10, "EUR")
    assert (bill.issue_date, bill.due_date) == (date(2026, 1, 15), date(2026, 1, 30))


async def test_no_bill_for_utility_returns_empty_bill(nen):
    ee = (await supplies_by_utility(nen))[Utility.ELECTRICITY]
    bill = await nen.async_fetch_bill(ee)
    assert (bill.amount, bill.status) == (None, BillStatus.UNKNOWN)


async def test_rejected_credentials_raise_auth_error(hass, monkeypatch):
    install_fake_cognito(monkeypatch, error=rejected())
    with pytest.raises(ProviderAuthError):
        await make_provider(hass).async_validate()


async def test_unreachable_cognito_is_not_auth_error(hass, monkeypatch):
    install_fake_cognito(monkeypatch, error=OSError("network down"))
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


async def test_network_error_on_api_is_provider_error(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch)
    aioclient_mock.get(f"{API}/profile/home-contexts", exc=ClientConnectionError())
    with pytest.raises(ProviderError):
        await make_provider(hass).async_list_supplies()


async def test_401_relogins_once_then_succeeds(hass, aioclient_mock, monkeypatch):
    cognito = install_fake_cognito(monkeypatch)
    calls = {"n": 0}

    async def first_401(method, url, data):
        calls["n"] += 1
        if calls["n"] == 1:
            return AiohttpClientMockResponse(method, url, status=401)
        return AiohttpClientMockResponse(method, url, json=load("home_contexts.json"))

    aioclient_mock.get(f"{API}/profile/home-contexts", side_effect=first_401)
    aioclient_mock.get(f"{API}/profile/details", json=load("profile_details.json"))
    supplies = await make_provider(hass).async_list_supplies()
    assert len(supplies) == 2
    assert cognito.logins == 2


async def test_second_401_is_provider_error_not_reauth(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch)
    aioclient_mock.get(f"{API}/profile/home-contexts", status=401)
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_list_supplies()
    assert not isinstance(err.value, ProviderAuthError)


async def test_bearer_header_and_raw_header(nen, aioclient_mock):
    ga = (await supplies_by_utility(nen))[Utility.GAS]
    await nen.async_fetch_contract(ga)
    headers = {str(url.path): h for _, url, _, h in aioclient_mock.mock_calls}
    assert headers["/profile/home-contexts"]["Authorization"] == "Bearer token-1"
    assert headers["/subscriptions/contract/sub-ga-1"]["Authorization"] == "token-1"


async def test_timeout_is_provider_error(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch)
    aioclient_mock.get(f"{API}/profile/home-contexts", exc=TimeoutError())
    with pytest.raises(ProviderError):
        await make_provider(hass).async_list_supplies()


async def test_estimated_consumption_is_flagged(nen):
    by = await supplies_by_utility(nen)
    assert (await nen.async_fetch_consumption(by[Utility.GAS])).estimated is True
    assert (await nen.async_fetch_consumption(by[Utility.ELECTRICITY])).estimated is False
