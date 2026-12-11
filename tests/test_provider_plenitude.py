"""Eni Plenitude provider adapter: session login, supplies and contract."""

import asyncio
import json
import logging
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from aiohttp import ClientConnectionError
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import DOMAIN
from custom_components.bill_pulse.models import SupplyStatus, Utility
from custom_components.bill_pulse.providers import PROVIDERS
from custom_components.bill_pulse.providers import plenitude_api as api
from custom_components.bill_pulse.providers.base import AuthField, ProviderAuthError, ProviderError
from custom_components.bill_pulse.providers.plenitude import PlenitudeProvider

from .plenitude_helpers import (
    PLENITUDE_FIXTURE_SECRETS,
    fill,
    gigya_error,
    install,
    load,
    make_provider,
    request_headers,
)

STORED = {"email": "test@example.com", "login_token": "lt-stored"}
# Gigya cookies after the first login in a fresh session (fake values): the
# firewall cookie (TS…) and the portal session cookies are not kept.
DEVICE_COOKIES_1 = [
    {"name": "glt_fake", "value": "glt-device-1", "domain": "login.eniplenitude.com"},
    {"name": "gmid", "value": "gm-device-1", "domain": "login.eniplenitude.com"},
    {"name": "ucid", "value": "uc-device-1", "domain": "login.eniplenitude.com"},
]


def test_registered_with_its_fields():
    assert PROVIDERS["plenitude"] is PlenitudeProvider
    assert PlenitudeProvider.NAME == "Eni Plenitude"
    assert PlenitudeProvider.AUTH_FIELDS == (AuthField("email", False), AuthField("password", True))
    assert PlenitudeProvider.POLL_INTERVAL == timedelta(hours=6)
    assert PlenitudeProvider.OWN_SESSION is True


# --- session ----------------------------------------------------------------------


async def test_login_with_password_then_keeps_only_the_login_token(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass)
    updates = []
    provider.on_credentials_update = updates.append

    assert await provider.async_validate() == "0000000000"

    assert fake.kinds() == ["page", "bootstrap", "login", "jwt", "jwe", "init"]
    form = fake.calls[2][1]
    assert form["APIKey"] == api.GIGYA_API_KEY
    assert form["loginID"] == "test@example.com"
    assert form["password"] == "pw-secret"
    assert form["sessionExpiration"] == "2592000"
    assert form["targetEnv"] == "jssdk"
    assert fake.calls[3][1]["login_token"] == "lt-login-1"
    stored = {"email": "test@example.com", "login_token": "lt-login-1", "gigya_cookies": DEVICE_COOKIES_1}
    assert provider.stored_credentials() == stored
    assert "password" not in provider._credentials
    assert updates == [stored]


async def test_account_id_is_lowercase(hass, aioclient_mock):
    fake = install(aioclient_mock)
    fake.init = [{**load("init.json"), "codiceCliente": "AB0000000000"}]
    assert await make_provider(hass, STORED).async_validate() == "ab0000000000"


async def test_stored_login_token_opens_the_portal_without_password(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    updates = []
    provider.on_credentials_update = updates.append

    await provider.async_validate()

    assert fake.kinds() == ["page", "bootstrap", "jwt", "jwe", "init"]
    assert fake.calls[2][1]["login_token"] == "lt-stored"
    jwe_headers = request_headers(aioclient_mock)[3]
    assert jwe_headers["JWT"] == "jwt-1"
    assert provider.stored_credentials() == STORED
    assert updates == []


async def test_portal_is_opened_once_for_several_requests(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    await provider.async_validate()
    await provider.async_list_supplies()
    assert fake.count("jwt") == 1 and fake.count("jwe") == 1 and fake.count("page") == 1


async def test_no_token_and_no_password_is_auth_error(hass, aioclient_mock):
    fake = install(aioclient_mock)
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, {"email": "test@example.com"}).async_validate()
    assert fake.calls == []


async def test_requests_present_themselves_as_firefox(hass, aioclient_mock):
    install(aioclient_mock)
    await make_provider(hass).async_list_supplies()
    agents = {h.get("User-Agent") for h in request_headers(aioclient_mock)}
    assert len(agents) == 1
    assert next(iter(agents)).startswith("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:")


def test_firefox_version_advances_with_time():
    assert "Firefox/160.0" in api.user_agent(date(2026, 11, 22))
    assert "Firefox/161.0" in api.user_agent(date(2026, 12, 22))
    assert "Firefox/160.0" in api.user_agent(date(2026, 1, 1))


@pytest.mark.parametrize("code", [403042, 401030, 403120])
async def test_rejected_login_is_auth_error_and_keeps_the_password(hass, aioclient_mock, code):
    fake = install(aioclient_mock)
    fake.login = [gigya_error(code)]
    provider = make_provider(hass)
    with pytest.raises(ProviderAuthError):
        await provider.async_validate()
    assert provider._credentials["password"] == "pw-secret"


async def test_other_gigya_login_errors_are_transient(hass, aioclient_mock):
    fake = install(aioclient_mock)
    fake.login = [gigya_error(500001)]
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


@pytest.mark.parametrize("code", [403005, 400006, 401020])
async def test_refused_gigya_session_is_auth_error(hass, aioclient_mock, code):
    fake = install(aioclient_mock)
    fake.jwt = [gigya_error(code)]
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, STORED).async_validate()
    assert fake.count("login") == 0


@pytest.mark.parametrize("code", [500001, 500028, 503001, -1, "oops"])
async def test_gigya_fault_on_the_session_check_is_transient(hass, aioclient_mock, code):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    await provider.async_validate()
    fake.supplies = [406]
    fake.jwt = [{"errorCode": code}]
    with pytest.raises(ProviderError) as err:
        await provider.async_list_supplies()
    assert not isinstance(err.value, ProviderAuthError)


async def test_gigya_fault_at_setup_does_not_start_reauth(hass, aioclient_mock, freezer):
    fake, entry = await _setup(hass, aioclient_mock, freezer)
    fake.jwt = [gigya_error(500001)]
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_refused_energy_profile_is_warned_once(hass, aioclient_mock, caplog):
    fake = install(aioclient_mock)
    fake.profile = [400]
    provider = make_provider(hass, STORED)
    await provider.async_list_supplies()
    await provider.async_list_supplies()
    records = [r for r in caplog.records if "energy profile unavailable" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.WARNING, logging.DEBUG]


@pytest.mark.parametrize(
    ("kind", "response"),
    [
        ("page", 403),
        ("login", 503),
        ("login", "<html>firewall</html>"),
        ("jwt", 502),
        ("jwt", {"errorCode": 0}),
        ("jwe", 500),
        ("jwe", 401),
        ("init", 500),
        ("init", 400),
        ("init", {"codiceCliente": None}),
        ("login", ClientConnectionError()),
        ("init", TimeoutError()),
    ],
)
async def test_transport_and_server_failures_are_provider_errors(hass, aioclient_mock, kind, response):
    fake = install(aioclient_mock)
    setattr(fake, kind, [response])
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


@pytest.mark.parametrize("expired", [301, 302, 303, 307, 308, 401, 403, 406, "<html>login</html>"])
async def test_expired_portal_session_is_reopened_once_without_password(hass, aioclient_mock, expired):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    await provider.async_validate()
    fake.supplies = [expired, load("supplies.json")]

    supplies = await provider.async_list_supplies()

    assert len(supplies) == 1
    assert fake.count("jwt") == 2 and fake.count("jwe") == 2
    assert fake.count("login") == 0
    assert fake.count("supplies") == 2


async def test_portal_expired_again_after_reopening_is_provider_error(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    await provider.async_validate()
    fake.supplies = [406]

    with pytest.raises(ProviderError) as err:
        await provider.async_list_supplies()

    assert not isinstance(err.value, ProviderAuthError)
    assert fake.count("jwt") == 2  # the first open and one reopening
    # The next update tries again.
    fake.supplies = [load("supplies.json")]
    assert len(await provider.async_list_supplies()) == 1


async def test_parallel_expiries_reopen_the_portal_once(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    await provider.async_validate()
    arrived = asyncio.Event()
    waiting = 0

    async def expired_once_both_arrived():
        # Both requests reach the portal before either sees the 406.
        nonlocal waiting
        waiting += 1
        if waiting == 2:
            arrived.set()
        await arrived.wait()
        return 406

    fake.init = [expired_once_both_arrived, expired_once_both_arrived, load("init.json")]

    await asyncio.gather(provider.async_validate(), provider.async_validate())

    assert fake.count("jwt") == 2


async def test_gigya_session_over_while_reopening_is_auth_error(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    await provider.async_validate()
    fake.supplies = [406]
    fake.jwt = [gigya_error(403005)]
    with pytest.raises(ProviderAuthError):
        await provider.async_list_supplies()


async def test_bad_request_is_not_a_session_expiry(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, STORED)
    await provider.async_validate()
    fake.supplies = [400]
    with pytest.raises(ProviderError):
        await provider.async_list_supplies()
    assert fake.count("jwt") == 1


# --- Gigya device cookies ---------------------------------------------------------


async def test_session_is_reopened_in_a_new_session_with_the_device_cookies(hass, aioclient_mock):
    fake = install(aioclient_mock)
    first = make_provider(hass)
    await first.async_validate()

    # A restart: a new provider, a new client session (empty cookie jar).
    second = make_provider(hass, first.stored_credentials())
    assert await second.async_validate() == "0000000000"

    assert fake.logins == 1 and fake.devices == 1
    bootstrap, jwt = [s for k, s in fake.sent if k in ("bootstrap", "jwt")][-2:]
    assert bootstrap["gmid"] == jwt["gmid"] == "gm-device-1"  # restored before the bootstrap
    assert second.stored_credentials() == first.stored_credentials()


async def test_without_the_device_cookies_the_stored_session_is_refused(hass, aioclient_mock):
    fake = install(aioclient_mock)
    first = make_provider(hass)
    await first.async_validate()
    stored = {k: v for k, v in first.stored_credentials().items() if k != "gigya_cookies"}
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, stored).async_validate()


async def test_device_cookies_are_kept_only_at_login(hass, aioclient_mock):
    install(aioclient_mock)
    provider = make_provider(hass)
    updates = []
    provider.on_credentials_update = updates.append
    await provider.async_validate()
    await provider.async_list_supplies()
    provider._client._portal_open = False  # a reopen sets new portal cookies
    await provider.async_list_supplies()
    assert len(updates) == 1
    assert provider.stored_credentials()["gigya_cookies"] == DEVICE_COOKIES_1


async def test_domain_cookie_is_sent_to_the_gigya_host(hass, aioclient_mock):
    fake = install(aioclient_mock)
    cookies = [{"name": "gmid", "value": "gm-device-9", "domain": ".eniplenitude.com"}]
    await make_provider(hass, {**STORED, "gigya_cookies": cookies}).async_validate()
    jwt = next(s for k, s in fake.sent if k == "jwt")
    assert jwt["gmid"] == "gm-device-9"


@pytest.mark.parametrize(
    "stored",
    [
        "gmid=x",
        {"gmid": "x"},
        [1, None, "gmid"],
        [{"name": "gmid", "value": "x"}],
        [{"name": "gmid", "value": 3, "domain": "login.eniplenitude.com"}],
        [{"name": "", "value": "x", "domain": "login.eniplenitude.com"}],
        [{"name": "gmid", "value": "x", "domain": "example.com"}],
        [{"name": "bad name;", "value": "x", "domain": "login.eniplenitude.com"}],
    ],
)
async def test_malformed_device_cookies_are_ignored(hass, aioclient_mock, stored):
    fake = install(aioclient_mock)
    provider = make_provider(hass, {**STORED, "gigya_cookies": stored})
    assert await provider.async_validate() == "0000000000"
    jwt = next(s for k, s in fake.sent if k == "jwt")
    assert jwt.get("gmid") == "gm-device-1"  # only the one the bootstrap set
    assert "gigya_cookies" not in provider.stored_credentials()


async def test_device_cookie_values_are_never_logged(hass, aioclient_mock, caplog):
    caplog.set_level(logging.DEBUG)
    install(aioclient_mock)
    first = make_provider(hass)
    await first.async_validate()
    await make_provider(hass, first.stored_credentials()).async_validate()
    for secret in ("gm-device", "uc-device", "glt-device", "gmid", "ucid", "glt_fake"):
        assert secret not in caplog.text, secret


# --- supplies -----------------------------------------------------------------------


async def test_electricity_supply(hass, aioclient_mock):
    fake = install(aioclient_mock)
    [supply] = await make_provider(hass, STORED).async_list_supplies()

    assert supply.key == "electricity-0000000002"
    assert supply.utility is Utility.ELECTRICITY
    assert supply.status is SupplyStatus.ACTIVE
    assert supply.provider == "plenitude"
    assert supply.label == "Plenitude Electricity"
    assert supply.private_ref == {
        "client_code": "0000000000",
        "account_code": "0000000001",
        "asset_id": "0000000002",
        "pod": "IT001E00000000",
        "pdr": None,
        "contract_id": "3000000001",
        "house_id": "4000000001",
        "offer_name": "PerNoi luce",
        "offer_type": "FISSA",
        "offer_start": "01/10/2026",
        "offer_end": "01/10/2028",
    }
    assert fake.calls[-1][1] == {"pod": "IT001E00000000", "pdr": ""}
    profile_url = str(aioclient_mock.mock_calls[-1][1])
    assert "/0000000001/users/0000000000/supplies" in profile_url


async def test_electricity_and_closed_gas_matched_by_client_type(hass, aioclient_mock):
    fake = install(aioclient_mock)
    fake.supplies = [load("supplies_dual.json")]
    fake.profile = [load("profile_dual.json")]

    electricity, gas = await make_provider(hass, STORED).async_list_supplies()

    assert [c[1] for c in fake.calls if c[0] == "profile"] == [{"pod": "IT001E00000000", "pdr": "00880000000000"}]
    assert (electricity.key, electricity.status) == ("electricity-0000000002", SupplyStatus.ACTIVE)
    assert (gas.key, gas.utility, gas.status) == ("gas-0000000006", Utility.GAS, SupplyStatus.CLOSED)
    assert gas.label == "Plenitude Gas"
    assert electricity.private_ref["house_id"] == "4000000001"
    assert gas.private_ref["house_id"] == "4000000002"
    assert gas.private_ref["pdr"] == "00880000000000"


async def test_gas_only_account_asks_the_profile_with_an_empty_pod(hass, aioclient_mock):
    fake = install(aioclient_mock)
    gas = {**load("supplies_dual.json")["fornitura"][1], "flagMidori": True, "status": "ATTIVO"}
    fake.supplies = [{"fornitura": [gas]}]
    fake.profile = [{"fornitureClienteMidori4FE": [load("profile_dual.json")["fornitureClienteMidori4FE"][1]]}]

    [supply] = await make_provider(hass, STORED).async_list_supplies()

    assert fake.calls[-1] == ("profile", {"pod": "", "pdr": "00880000000000"})
    assert supply.private_ref["contract_id"] == "3000000001"


async def test_no_profile_request_without_the_consumption_analysis(hass, aioclient_mock):
    fake = install(aioclient_mock)
    item = {**load("supplies.json")["fornitura"][0], "flagMidori": False}
    fake.supplies = [{"fornitura": [item]}]
    [supply] = await make_provider(hass, STORED).async_list_supplies()
    assert fake.count("profile") == 0
    assert supply.private_ref["contract_id"] is None


@pytest.mark.parametrize("failure", [400, 500])
async def test_failed_profile_keeps_the_supplies(hass, aioclient_mock, failure):
    fake = install(aioclient_mock)
    fake.profile = [failure]
    [supply] = await make_provider(hass, STORED).async_list_supplies()
    assert supply.key == "electricity-0000000002"
    assert supply.private_ref["contract_id"] is None and supply.private_ref["house_id"] is None


async def test_second_supply_of_a_utility_is_numbered_and_odd_items_skipped(hass, aioclient_mock):
    fake = install(aioclient_mock)
    first = load("supplies.json")["fornitura"][0]
    second = {**first, "assetId": "0000000008", "pod": "IT001E00000002"}
    fake.supplies = [{"fornitura": [first, second, {**first, "assetId": None}, {**first, "tipo": "WATER"}]}]
    fake.profile = [{"fornitureClienteMidori4FE": []}]

    supplies = await make_provider(hass, STORED).async_list_supplies()

    assert [(s.key, s.label, s.index) for s in supplies] == [
        ("electricity-0000000002", "Plenitude Electricity", 1),
        ("electricity-0000000008", "Plenitude Electricity 2", 2),
    ]


async def test_supplies_without_a_list_is_provider_error(hass, aioclient_mock):
    fake = install(aioclient_mock)
    fake.supplies = [{"fornitura": "nope"}]
    with pytest.raises(ProviderError):
        await make_provider(hass, STORED).async_list_supplies()


# --- contract and pending blocks ---------------------------------------------------------


async def _supplies(hass, aioclient_mock, items=None):
    fake = install(aioclient_mock)
    if items is not None:
        fake.supplies = [{"fornitura": items}]
        fake.profile = [{"fornitureClienteMidori4FE": []}]
    provider = make_provider(hass, STORED)
    return provider, await provider.async_list_supplies(), fake


async def test_fixed_electricity_contract(hass, aioclient_mock):
    provider, [supply], fake = await _supplies(hass, aioclient_mock)
    calls = len(fake.calls)

    contract = await provider.async_fetch_contract(supply)

    assert contract.offer_name == "PerNoi luce"
    assert contract.price_type == "fixed"
    assert contract.unit_price is None and contract.price_spread is None
    assert contract.fixed_fee_monthly is None and contract.monthly_installment is None and contract.annual_cap is None
    assert contract.end_date == date(2028, 10, 1)
    assert contract.unit == "kWh"
    assert len(fake.calls) == calls  # read from the list of supplies


@pytest.mark.parametrize(
    ("offer_type", "price_type"),
    [("FISSA", "fixed"), ("VARIABILE", "variable"), ("INDICIZZATA", "variable"), ("MISTA", None), (None, None)],
)
async def test_price_type(hass, aioclient_mock, offer_type, price_type):
    item = {**load("supplies.json")["fornitura"][0], "tipologiaOfferta": offer_type}
    provider, [supply], _ = await _supplies(hass, aioclient_mock, [item])
    assert (await provider.async_fetch_contract(supply)).price_type == price_type


async def test_gas_contract_is_in_smc(hass, aioclient_mock):
    gas = load("supplies_dual.json")["fornitura"][1]
    provider, [supply], _ = await _supplies(hass, aioclient_mock, [gas])
    contract = await provider.async_fetch_contract(supply)
    assert (contract.offer_name, contract.price_type, contract.unit) == ("PerNoi gas", "variable", "Smc")
    assert contract.end_date == date(2026, 3, 1)


@pytest.mark.parametrize("end", [None, "", "2028-10-01", "31/02/2028", 20281001])
async def test_unreadable_end_date_is_null(hass, aioclient_mock, end):
    item = {**load("supplies.json")["fornitura"][0], "dataFineValiditaCE": end}
    provider, [supply], _ = await _supplies(hass, aioclient_mock, [item])
    assert (await provider.async_fetch_contract(supply)).end_date is None


# --- config flow, reauth and setup -------------------------------------------------------


async def test_config_flow_stores_the_login_token_not_the_password(hass, aioclient_mock):
    install(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "plenitude"})
    assert set(result["data_schema"].schema) == {"email", "password"}
    with patch("custom_components.bill_pulse.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "test@example.com", "password": "pw-secret"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Eni Plenitude"
    assert result["data"] == {"provider": "plenitude", "email": "test@example.com", "login_token": "lt-login-1",
                              "gigya_cookies": DEVICE_COOKIES_1}
    assert result["result"].unique_id == "plenitude_0000000000"


async def test_entry_created_by_the_flow_opens_the_session_on_its_own_device(hass, aioclient_mock, freezer):
    # The real bug: the session was refused (Gigya 403005) at the first setup
    # because the new session presented a new device.
    freezer.move_to("2026-11-29 12:00:00+00:00")
    fake = install(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "plenitude"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": "test@example.com", "password": "pw-secret"})
    await hass.async_block_till_done()

    entry = result["result"]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert fake.logins == 1 and fake.devices == 1
    assert "password" not in entry.data

async def test_config_flow_uses_a_session_of_its_own(hass, aioclient_mock):
    install(aioclient_mock)
    sessions = []
    original = PlenitudeProvider.__init__

    def spy(self, session, credentials):
        sessions.append(session)
        original(self, session, credentials)

    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    with patch.object(PlenitudeProvider, "__init__", spy), patch(
        "custom_components.bill_pulse.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "plenitude"})
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "test@example.com", "password": "pw-secret"})
    assert sessions and sessions[0] is not async_get_clientsession(hass)
    assert sessions[0].closed  # detached after the validation


PLENITUDE_DATA = {
    "provider": "plenitude", "email": "test@example.com", "login_token": "lt-stored",
    "gigya_cookies": [{"name": "gmid", "value": "gm-device-7", "domain": "login.eniplenitude.com"}],
}


async def _setup(hass, aioclient_mock, freezer, data=PLENITUDE_DATA):
    freezer.move_to("2026-11-29 12:00:00+00:00")
    fake = install(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="plenitude_0000000000", data=dict(data))
    entry.add_to_hass(hass)
    return fake, entry


async def test_entry_uses_a_session_of_its_own(hass, aioclient_mock, freezer):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    _, entry = await _setup(hass, aioclient_mock, freezer)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    session = entry.runtime_data.provider._session
    # Created during the entry setup: Home Assistant detaches it on unload.
    assert session is not async_get_clientsession(hass)


async def test_reauth_after_the_gigya_session_ends_stores_a_new_token(hass, aioclient_mock, freezer):
    fake, entry = await _setup(hass, aioclient_mock, freezer)
    fake.jwt = [gigya_error(403005), {"errorCode": 0, "id_token": "jwt-new"}]
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == config_entries.SOURCE_REAUTH

    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": "pw-secret"})
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    data = dict(entry.data)
    assert data.keys() == {"provider", "email", "login_token", "gigya_cookies"}
    assert (data["email"], data["login_token"]) == ("test@example.com", "lt-login-1")
    assert {c["name"] for c in data["gigya_cookies"]} == {"glt_fake", "gmid", "ucid"}
    # The reload after the reauth opens the session on the device of the new login.
    assert entry.state is config_entries.ConfigEntryState.LOADED
    login = next(body for kind, body in fake.calls if kind == "login")
    assert login["loginID"] == "test@example.com"


async def test_entry_exposes_no_ids_and_diagnostics_redact_the_token(hass, aioclient_mock, freezer, caplog):
    from custom_components.bill_pulse.diagnostics import async_get_config_entry_diagnostics

    caplog.set_level(logging.DEBUG)
    fake, entry = await _setup(hass, aioclient_mock, freezer)
    fill(fake, 2026, 10)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    states = hass.states.async_all("sensor")
    assert states
    [summary] = [s for s in states if "supply_label" in s.attributes]
    assert summary.attributes["contract"]["offer_name"] == "PerNoi luce"
    assert summary.attributes["consumption"]["period"] == "2026-10"
    assert summary.attributes["consumption"]["tou_share"] is not None
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"]["data"]["login_token"] == "**REDACTED**"
    assert diag["entry"]["data"]["gigya_cookies"] == "**REDACTED**"
    dumped = json.dumps(
        [{"state": s.state, "attrs": dict(s.attributes)} for s in states] + [diag], default=str
    )
    # The test harness's mock Store logs the data it writes; Home Assistant's
    # Store logs only the key, so those records are not ours.
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name != "pytest_homeassistant_custom_component.common")
    for secret in [*PLENITUDE_FIXTURE_SECRETS, "lt-stored"]:
        assert secret not in dumped, secret
        assert secret not in logs, secret


async def test_logs_never_contain_ids_tokens_or_email(hass, aioclient_mock, caplog):
    caplog.set_level(logging.DEBUG)
    fake = install(aioclient_mock)
    fake.supplies = [load("supplies_dual.json")]
    fake.profile = [400]
    provider = make_provider(hass)
    await provider.async_validate()
    fake.supplies = [406, load("supplies_dual.json")]
    await provider.async_list_supplies()
    fake.supplies = [406]
    fake.jwt = [gigya_error(403005)]
    with pytest.raises(ProviderAuthError):
        await provider.async_list_supplies()
    fake.login = [gigya_error(403042)]
    with pytest.raises(ProviderAuthError):
        await make_provider(hass).async_validate()

    assert "Gigya 403042" in caplog.text
    assert "/conti/…/lista-forniture: HTTP 406" in caplog.text
    for secret in PLENITUDE_FIXTURE_SECRETS:
        assert secret not in caplog.text, secret


async def test_device_cookie_raw_value_round_trips_through_a_real_jar():
    """A restored cookie is sent exactly as the login session sent it ("=" and "/" included)."""
    import aiohttp
    from yarl import URL

    from custom_components.bill_pulse.providers.plenitude_api import PlenitudeClient

    raw = "st2.s.AcbH/Ab==.x|y"
    login = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar())
    login.cookie_jar.update_cookies({"glt_k": raw}, URL("https://login.eniplenitude.com/"))
    first = PlenitudeClient(login, None)
    first._keep_device_cookies()
    url = URL("https://login.eniplenitude.com/accounts.getJWT")
    expected = login.cookie_jar.filter_cookies(url)["glt_k"].coded_value
    await login.close()
    fresh = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar())
    try:
        PlenitudeClient(fresh, "token", first.device_cookies)._restore_device_cookies()
        assert fresh.cookie_jar.filter_cookies(url)["glt_k"].coded_value == expected
    finally:
        await fresh.close()
