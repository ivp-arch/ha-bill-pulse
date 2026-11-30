"""NeN provider adapter."""

import logging
from datetime import date
from unittest.mock import patch

import pytest
from aiohttp import ClientConnectionError
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.bill_pulse.const import DOMAIN
from custom_components.bill_pulse.models import BillStatus, Granularity, SupplyStatus, Utility
from custom_components.bill_pulse.providers import PROVIDERS
from custom_components.bill_pulse.providers.base import ProviderAuthError, ProviderError
from custom_components.bill_pulse.providers.nen import NenProvider, _month_period, parse_number

from .nen_helpers import API, STORED, install_fake_cognito, load, make_provider, mock_backend, rejected

LOGGER = "custom_components.bill_pulse.providers.nen"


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
    # One login with the password, then the refresh token renews the ID token.
    assert (cognito.logins, cognito.renewals, cognito.renewed_with) == (1, 1, ["rt-1"])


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


# --- refresh token -----------------------------------------------------------------


async def test_password_login_keeps_a_refresh_token_never_the_password(hass, monkeypatch, freezer):
    freezer.move_to("2026-11-29 10:15:30+00:00")
    install_fake_cognito(monkeypatch)
    provider = make_provider(hass)
    updates = []
    provider.on_credentials_update = updates.append
    assert await provider.async_validate() == "test@example.com"
    expected = {"username": "Test@Example.com", "refresh_token": "rt-1",
                "signed_in_at": "2026-11-29T10:15:30+00:00"}
    assert provider.stored_credentials() == expected
    assert "password" not in provider._credentials
    assert updates == [expected]


async def test_stored_refresh_token_renews_without_a_password(hass, aioclient_mock, monkeypatch):
    cognito = install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock)
    provider = make_provider(hass, STORED)
    updates = []
    provider.on_credentials_update = updates.append
    assert len(await provider.async_list_supplies()) == 2
    assert (cognito.logins, cognito.renewals, cognito.renewed_with) == (0, 1, ["rt-stored"])
    assert updates == []  # Cognito kept the refresh token: nothing to write
    assert provider.stored_credentials() == STORED


@pytest.mark.parametrize("stored", [STORED, {k: v for k, v in STORED.items() if k != "signed_in_at"}])
async def test_rotated_refresh_token_is_handed_back(hass, aioclient_mock, monkeypatch, stored):
    install_fake_cognito(monkeypatch, rotate="rt-rotated")
    mock_backend(aioclient_mock)
    provider = make_provider(hass, stored)
    updates = []
    provider.on_credentials_update = updates.append
    await provider.async_list_supplies()
    # Never a null: without a sign-in time the key is left out.
    assert updates == [{**stored, "refresh_token": "rt-rotated"}]
    assert provider.stored_credentials()["refresh_token"] == "rt-rotated"


async def test_refused_refresh_on_profile_details_is_auth_error(hass, aioclient_mock, monkeypatch):
    cognito = install_fake_cognito(monkeypatch)

    async def expired(method, url, data):
        cognito.error = rejected()  # the renewal after this 401 is refused
        return AiohttpClientMockResponse(method, url, status=401)

    aioclient_mock.get(f"{API}/profile/home-contexts", json=load("home_contexts.json"))
    aioclient_mock.get(f"{API}/profile/details", side_effect=expired)
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, STORED).async_list_supplies()


async def test_refused_refresh_token_logs_its_age_and_asks_for_the_password(hass, monkeypatch, freezer, caplog):
    freezer.move_to("2026-11-29 12:00:00+00:00")
    cognito = install_fake_cognito(monkeypatch, error=rejected())
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    provider = make_provider(hass, STORED)
    with pytest.raises(ProviderAuthError):
        await provider.async_validate()
    assert cognito.logins == 0  # no password to try
    lines = [r.getMessage() for r in caplog.records if "refresh token refused" in r.getMessage()]
    assert lines == ["NeN: refresh token refused after 3.0 days"]
    for secret in ("rt-stored", "test@example.com", "Test@Example.com"):
        assert secret not in caplog.text


async def test_refused_refresh_token_without_a_sign_in_time(hass, monkeypatch, caplog):
    install_fake_cognito(monkeypatch, error=rejected())
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    provider = make_provider(hass, {"username": "test@example.com", "refresh_token": "rt-stored"})
    with pytest.raises(ProviderAuthError):
        await provider.async_validate()
    assert "NeN: refresh token refused, age unknown" in caplog.text


@pytest.mark.parametrize("error", [OSError("network down"), rejected("InternalErrorException"),
                                   rejected("TooManyRequestsException")])
async def test_refresh_failing_for_other_reasons_is_not_auth_error(hass, monkeypatch, error):
    install_fake_cognito(monkeypatch, error=error)
    with pytest.raises(ProviderError) as err:
        await make_provider(hass, STORED).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


async def test_nothing_stored_asks_for_the_password(hass, monkeypatch):
    cognito = install_fake_cognito(monkeypatch)
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, {"username": "test@example.com"}).async_validate()
    assert (cognito.logins, cognito.renewals) == (0, 0)


# --- setup, migration and flows ---------------------------------------------------


def count_providers():
    """Count NenProvider instances: one per setup (or validation in a flow)."""
    created = []
    original = NenProvider.__init__

    def spy(self, session, credentials):
        created.append(dict(credentials))
        original(self, session, credentials)

    return created, patch.object(NenProvider, "__init__", spy)


async def test_old_entry_with_a_password_migrates_at_setup(hass, aioclient_mock, monkeypatch, freezer):
    freezer.move_to("2026-11-29 12:00:00+00:00")
    cognito = install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="nen_test@example.com",
                            data={"provider": "nen", "username": "test@example.com", "password": "pw"})
    entry.add_to_hass(hass)
    created, spy = count_providers()
    with spy:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert dict(entry.data) == {"provider": "nen", "username": "test@example.com", "refresh_token": "rt-1",
                                "signed_in_at": "2026-11-29T12:00:00+00:00"}
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert len(created) == 1  # the provider wrote the data: no reload
    assert cognito.logins == 1


async def test_entry_from_the_flow_stays_loaded_without_the_password(hass, aioclient_mock, monkeypatch):
    cognito = install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock)
    created, spy = count_providers()
    with spy:
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "nen"})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "test@example.com", "password": "pw"})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert set(entry.data) == {"provider", "username", "refresh_token", "signed_in_at"}
    assert entry.data["refresh_token"] == "rt-1"
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert len(created) == 2  # the flow's validation and one setup
    assert (cognito.logins, cognito.renewed_with) == (1, ["rt-1"])


async def test_reauth_replaces_the_refused_refresh_token(hass, aioclient_mock, monkeypatch, freezer):
    freezer.move_to("2026-11-29 12:00:00+00:00")
    install_fake_cognito(monkeypatch, error=rejected())
    mock_backend(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="nen_test@example.com", data={"provider": "nen", **STORED})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == config_entries.SOURCE_REAUTH

    cognito = install_fake_cognito(monkeypatch)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": "pw"})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert dict(entry.data) == {"provider": "nen", "username": "test@example.com", "refresh_token": "rt-1",
                                "signed_in_at": "2026-11-29T12:00:00+00:00"}
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert cognito.logins == 1


async def test_refused_refresh_on_a_loaded_entry_reauths_with_one_new_setup(hass, aioclient_mock, monkeypatch, freezer):
    freezer.move_to("2026-11-29 12:00:00+00:00")
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="nen_test@example.com", data={"provider": "nen", **STORED})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED

    install_fake_cognito(monkeypatch, error=rejected())
    coordinator = entry.runtime_data
    coordinator.provider._token = None
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == config_entries.SOURCE_REAUTH

    install_fake_cognito(monkeypatch)
    created, spy = count_providers()
    with spy:
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": "pw"})
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert dict(entry.data) == {"provider": "nen", "username": "test@example.com", "refresh_token": "rt-1",
                                "signed_in_at": "2026-11-29T12:00:00+00:00"}
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # The flow's validation (with the password) plus exactly one new setup.
    assert ["password" in c for c in created] == [True, False]


OLD_DATA = {"provider": "nen", "username": "test@example.com", "password": "pw"}


async def test_old_entry_migration_with_a_network_error_changes_nothing(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch, error=OSError("network down"))
    mock_backend(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="nen_test@example.com", data=dict(OLD_DATA))
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert dict(entry.data) == OLD_DATA
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_old_entry_migration_with_a_rejected_password_asks_again(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch, error=rejected())
    mock_backend(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="nen_test@example.com", data=dict(OLD_DATA))
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert dict(entry.data) == OLD_DATA
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == config_entries.SOURCE_REAUTH
