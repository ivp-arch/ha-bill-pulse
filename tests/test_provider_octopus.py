"""Octopus Energy Italy provider adapter: authentication and supplies."""

import logging
from datetime import timedelta
from unittest.mock import patch

import pytest
from aiohttp import ClientConnectionError
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.bill_pulse.const import DOMAIN
from custom_components.bill_pulse.models import SupplyStatus, Utility
from custom_components.bill_pulse.providers import PROVIDERS
from custom_components.bill_pulse.providers import octopus as octopus_module
from custom_components.bill_pulse.providers.base import AuthField, ProviderAuthError, ProviderError
from custom_components.bill_pulse.providers.octopus import OctopusProvider

from .octopus_helpers import (
    OCTOPUS_FIXTURE_SECRETS,
    auth_headers,
    install,
    kraken_error,
    load,
    make_provider,
    token_response,
)


def test_registered_with_its_fields():
    assert PROVIDERS["octopus"] is OctopusProvider
    assert OctopusProvider.NAME == "Octopus Energy"
    assert OctopusProvider.AUTH_FIELDS == (AuthField("email", False), AuthField("password", True))
    assert OctopusProvider.POLL_INTERVAL == timedelta(hours=6)


# --- authentication -----------------------------------------------------------


async def test_login_with_password_then_keeps_only_the_refresh_token(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    provider = make_provider(hass)
    updates = []
    provider.on_credentials_update = updates.append

    assert await provider.async_validate() == "a-00000000"

    assert kraken.calls[0] == ("login", {"email": "Test@Example.com", "password": "pw-secret"})
    assert kraken.refreshes == 0
    stored = {"email": "Test@Example.com", "refresh_token": "rt-login-1"}
    assert provider.stored_credentials() == stored
    assert "password" not in provider._credentials
    assert updates == [stored]


async def test_token_is_sent_raw_without_bearer(hass, aioclient_mock):
    install(aioclient_mock)
    await make_provider(hass).async_list_supplies()
    assert auth_headers(aioclient_mock) == [None, "jwt-1", "jwt-1"]


async def test_refresh_token_is_used_instead_of_the_password(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    provider = make_provider(hass, {"email": "test@example.com", "refresh_token": "rt-old"})
    updates = []
    provider.on_credentials_update = updates.append

    await provider.async_list_supplies()

    assert kraken.logins == 0
    assert kraken.calls[0] == ("refresh", {"refreshToken": "rt-old"})
    assert provider.stored_credentials() == {"email": "test@example.com", "refresh_token": "rt-refreshed-1"}
    assert updates == [{"email": "test@example.com", "refresh_token": "rt-refreshed-1"}]


async def test_unchanged_refresh_token_is_not_reported(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.refresh = [token_response(1, "rt-old")]
    provider = make_provider(hass, {"email": "test@example.com", "refresh_token": "rt-old"})
    updates = []
    provider.on_credentials_update = updates.append

    await provider.async_list_supplies()

    assert updates == []
    assert provider.stored_credentials() == {"email": "test@example.com", "refresh_token": "rt-old"}


async def test_refresh_without_new_refresh_token_keeps_the_old_one(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.refresh = [token_response(1, None)]
    provider = make_provider(hass, {"email": "test@example.com", "refresh_token": "rt-old"})
    updates = []
    provider.on_credentials_update = updates.append
    await provider.async_list_supplies()
    assert updates == []
    assert provider.stored_credentials()["refresh_token"] == "rt-old"


async def test_access_token_reused_for_55_minutes_then_renewed(hass, aioclient_mock, monkeypatch):
    kraken = install(aioclient_mock)
    now = [1000.0]
    monkeypatch.setattr(octopus_module.time, "monotonic", lambda: now[0])
    provider = make_provider(hass)

    await provider.async_list_supplies()
    now[0] += 54 * 60
    await provider.async_list_supplies()
    assert (kraken.logins, kraken.refreshes) == (1, 0)

    now[0] += 2 * 60
    await provider.async_list_supplies()
    # Renewed with the refresh token from the login, never with the password again.
    assert (kraken.logins, kraken.refreshes) == (1, 1)
    assert ("refresh", {"refreshToken": "rt-login-1"}) in kraken.calls


async def test_expired_token_on_a_query_renews_once_and_repeats(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.accounts = [kraken_error("KT-CT-1124", "Signature of the JWT has expired."), load("accounts.json")]
    provider = make_provider(hass)

    assert len(await provider.async_list_supplies()) == 2

    assert [k for k, _ in kraken.calls] == ["login", "accounts", "refresh", "accounts", "supply_points"]
    assert auth_headers(aioclient_mock)[3] == "jwt-101"


async def test_token_still_rejected_after_renewal_is_not_reauth(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.accounts = [kraken_error("KT-CT-1124", "Signature of the JWT has expired.")]
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_list_supplies()
    assert not isinstance(err.value, ProviderAuthError)
    assert kraken.refreshes == 1


@pytest.mark.parametrize("code", ["KT-CT-1134", "KT-CT-1135"])
async def test_rejected_refresh_token_is_auth_error(hass, aioclient_mock, code):
    kraken = install(aioclient_mock)
    kraken.refresh = [kraken_error(code)]
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, {"email": "e", "refresh_token": "rt-old"}).async_list_supplies()


async def test_refresh_rejected_after_expired_token_is_auth_error(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.accounts = [kraken_error("KT-CT-1124", "Signature of the JWT has expired.")]
    kraken.refresh = [kraken_error("KT-CT-1134")]
    with pytest.raises(ProviderAuthError):
        await make_provider(hass).async_list_supplies()
    assert kraken.logins == 1  # no second password login: the password is gone


async def test_rejected_login_is_auth_error(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.login = [kraken_error("KT-CT-1138", "Please make sure the provided email address and password are correct.")]
    provider = make_provider(hass)
    with pytest.raises(ProviderAuthError):
        await provider.async_validate()


async def test_no_refresh_token_and_no_password_is_auth_error(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, {"email": "test@example.com"}).async_validate()
    assert kraken.calls == []


@pytest.mark.parametrize("kind", ["login", "accounts"])
async def test_internal_error_is_provider_error(hass, aioclient_mock, kind):
    kraken = install(aioclient_mock)
    setattr(kraken, kind, [kraken_error("KT-CT-7899", "An internal error occurred.")])
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


@pytest.mark.parametrize("error", [
    kraken_error("KT-CT-1113", "Disabled GraphQL field requested."),
    {"errors": [{"message": "Something went wrong."}]},
])
async def test_token_errors_unrelated_to_credentials_are_not_auth(hass, aioclient_mock, error):
    kraken = install(aioclient_mock)
    kraken.refresh = [error]
    with pytest.raises(ProviderError) as err:
        await make_provider(hass, {"email": "e", "refresh_token": "rt-old"}).async_list_supplies()
    assert not isinstance(err.value, ProviderAuthError)


async def test_rate_limited_login_is_provider_error(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.login = [kraken_error("KT-CT-1199", "Too many requests.")]
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


@pytest.mark.parametrize("failure", [500, 403, ClientConnectionError(), TimeoutError()])
@pytest.mark.parametrize("kind", ["login", "accounts"])
async def test_transport_failures_are_provider_errors(hass, aioclient_mock, kind, failure):
    kraken = install(aioclient_mock)
    setattr(kraken, kind, [failure])
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


async def test_failed_login_keeps_the_password(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.login = [500, token_response(1, "rt-login-1")]
    provider = make_provider(hass)
    with pytest.raises(ProviderError):
        await provider.async_validate()
    assert await provider.async_validate() == "a-00000000"


async def test_empty_data_is_provider_error(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.accounts = [{"data": None}]
    with pytest.raises(ProviderError):
        await make_provider(hass).async_validate()


async def test_no_account_is_provider_error(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.accounts = [{"data": {"viewer": {"accounts": []}}}]
    with pytest.raises(ProviderError) as err:
        await make_provider(hass).async_validate()
    assert not isinstance(err.value, ProviderAuthError)


# --- supplies -----------------------------------------------------------------


async def test_supplies_active_gas_and_closed_electricity(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    supplies = await make_provider(hass).async_list_supplies()

    assert [(s.key, s.utility, s.status, s.label, s.index, s.provider) for s in supplies] == [
        ("electricity-700001", Utility.ELECTRICITY, SupplyStatus.CLOSED, "Octopus Electricity", 1, "octopus"),
        ("gas-800001", Utility.GAS, SupplyStatus.ACTIVE, "Octopus Gas", 1, "octopus"),
    ]
    assert supplies[0].private_ref == {
        "account_number": "A-00000000", "property_id": "900001", "point_id": "700001",
        "pod": "IT001E00000000", "ledger_number": "L-EE-00000000"}
    assert supplies[1].private_ref == {
        "account_number": "A-00000000", "property_id": "900001", "point_id": "800001",
        "pdr": "00880000000000", "ledger_number": "L-GA-00000000"}
    assert ("supply_points", {"accountNumber": "A-00000000"}) in kraken.calls


async def test_second_supply_of_a_utility_is_numbered(hass, aioclient_mock, caplog):
    kraken = install(aioclient_mock)
    kraken.supply_points = [load("supply_points_two_properties.json")]
    caplog.set_level(logging.DEBUG, logger=octopus_module.__name__)

    supplies = await make_provider(hass).async_list_supplies()

    assert [(s.label, s.index, s.status) for s in supplies] == [
        ("Octopus Electricity", 1, SupplyStatus.ACTIVE),
        ("Octopus Electricity 2", 2, SupplyStatus.CLOSED),
    ]
    assert supplies[1].private_ref["property_id"] == "900002"
    assert "FAKE_UNKNOWN_STATUS" in caplog.text
    for secret in OCTOPUS_FIXTURE_SECRETS:
        assert secret not in caplog.text


async def test_electricity_and_gas_points_with_the_same_id_get_distinct_keys(hass, aioclient_mock):
    kraken = install(aioclient_mock)
    kraken.supply_points = [load("supply_points_same_id.json")]
    supplies = await make_provider(hass).async_list_supplies()
    assert [s.key for s in supplies] == ["electricity-700001", "gas-700001"]
    assert [s.private_ref["point_id"] for s in supplies] == ["700001", "700001"]


async def test_ids_only_in_private_ref(hass, aioclient_mock):
    install(aioclient_mock)
    for supply in await make_provider(hass).async_list_supplies():
        public = f"{supply!r} {supply.key} {supply.label}"
        for secret in OCTOPUS_FIXTURE_SECRETS:
            assert secret not in public


# --- config flow ----------------------------------------------------------------


async def test_config_flow_stores_the_refresh_token_not_the_password(hass, aioclient_mock):
    install(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "octopus"})
    assert result["step_id"] == "credentials"
    assert set(result["data_schema"].schema) == {"email", "password"}
    with patch("custom_components.bill_pulse.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "test@example.com", "password": "pw-secret"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Octopus Energy"
    assert result["data"] == {"provider": "octopus", "email": "test@example.com", "refresh_token": "rt-login-1"}
    assert result["result"].unique_id == "octopus_a-00000000"


def test_credential_fields_have_labels():
    import json
    from pathlib import Path

    component = Path(octopus_module.__file__).parents[1]
    for name in ("strings.json", "translations/it.json", "translations/en.json"):
        steps = json.loads((component / name).read_text())["config"]["step"]
        for field in OctopusProvider.AUTH_FIELDS:
            assert field.key in steps["credentials"]["data"], (name, field.key)
            if field.secret:
                assert field.key in steps["reauth_confirm"]["data"], (name, field.key)


def test_credentials_description_does_not_claim_the_password_is_stored():
    import json
    from pathlib import Path

    component = Path(octopus_module.__file__).parents[1]
    expected = {
        "strings.json": "Usa le stesse credenziali dell'area clienti di {provider}. "
                        "Home Assistant conserva quanto serve per riaccedere (anche nei backup).",
        "translations/en.json": "Use the same credentials as the {provider} customer area. "
                                "Home Assistant keeps what it needs to sign in again (backups included).",
    }
    for name, text in expected.items():
        step = json.loads((component / name).read_text())["config"]["step"]["credentials"]
        assert step["description"] == text


# --- blocks (Task 3) ------------------------------------------------------------

from datetime import date  # noqa: E402

from custom_components.bill_pulse.models import BillStatus, Granularity  # noqa: E402

NOW = "2026-11-29 12:00:00+00:00"


@pytest.fixture
async def octo(hass, aioclient_mock, freezer):
    freezer.move_to(NOW)
    kraken = install(aioclient_mock)
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    return provider, kraken, supplies


def last_call(kraken, kind):
    return [v for k, v in kraken.calls if k == kind][-1]


async def test_electricity_consumption_is_the_difference_of_the_last_two_readings(octo):
    provider, kraken, supplies = octo
    c = await provider.async_fetch_consumption(supplies[Utility.ELECTRICITY])
    assert (c.value, c.unit, c.period, c.granularity, c.estimated) == (
        5.139, "kWh", "2026-09-30", Granularity.DAY, False)
    assert last_call(kraken, "measurements") == {
        "propertyId": "900001", "pod": "IT001E00000000", "startOn": "2025-10-25", "last": 2}


@pytest.mark.parametrize("fixture", ["measurements_ee_reset.json", "measurements_ee_one.json",
                                     "measurements_ee_none.json"])
async def test_electricity_reset_or_missing_readings_give_null(octo, fixture):
    # Review Focus 3: meter reset/replaced (negative difference) or one reading.
    provider, kraken, supplies = octo
    kraken.measurements = [load(fixture)]
    c = await provider.async_fetch_consumption(supplies[Utility.ELECTRICITY])
    assert (c.value, c.unit, c.period, c.granularity) == (None, "kWh", None, Granularity.DAY)


async def test_gas_consumption_is_monthly(octo):
    provider, kraken, supplies = octo
    c = await provider.async_fetch_consumption(supplies[Utility.GAS])
    assert (c.value, c.unit, c.period, c.granularity, c.estimated) == (
        10.0, "m³", "2026-10", Granularity.MONTH, False)
    assert last_call(kraken, "gas_readings") == {
        "accountNumber": "A-00000000", "pdr": "00880000000000", "dateFrom": "2025-10-25", "first": 2}


async def test_gas_estimated_reading_is_flagged(octo):
    provider, kraken, supplies = octo
    kraken.gas_readings = [load("gas_readings_estimated.json")]
    c = await provider.async_fetch_consumption(supplies[Utility.GAS])
    assert (c.value, c.estimated) == (10.0, True)


async def test_gas_reset_gives_null(octo):
    provider, kraken, supplies = octo
    kraken.gas_readings = [load("gas_readings_reset.json")]
    c = await provider.async_fetch_consumption(supplies[Utility.GAS])
    assert (c.value, c.unit, c.period, c.granularity) == (None, "m³", None, Granularity.MONTH)


async def test_fixed_gas_contract_from_the_current_product(octo):
    provider, kraken, supplies = octo
    c = await provider.async_fetch_contract(supplies[Utility.GAS])
    assert c.offer_name == "Octopus Fissa 12M Gas"
    assert (c.price_type, c.unit_price, c.price_spread) == ("fixed", 0.36, None)
    assert (c.fixed_fee_monthly, c.unit) == (7.0, "Smc")
    # validTo 2026-12-31T23:00Z is midnight in Rome: the contract ends on Dec 31.
    assert c.end_date == date(2026, 12, 31)
    assert (c.monthly_installment, c.annual_cap) == (None, None)
    assert last_call(kraken, "gas_contract") == {"accountNumber": "A-00000000"}


async def test_variable_contract_has_spread_and_no_unit_price(octo, freezer):
    provider, kraken, supplies = octo
    freezer.move_to("2027-01-15 12:00:00+00:00")
    kraken.gas_contract = [load("contract_ga_variable.json")]
    c = await provider.async_fetch_contract(supplies[Utility.GAS])
    assert c.offer_name == "Octopus Flex Gas"
    assert (c.price_type, c.unit_price, c.price_spread) == ("variable", None, 0.06)
    assert (c.fixed_fee_monthly, c.end_date) == (7.0, None)


async def test_contract_from_the_active_agreement_without_product(octo):
    provider, kraken, supplies = octo
    kraken.gas_contract = [load("contract_ga_agreement_only.json")]
    c = await provider.async_fetch_contract(supplies[Utility.GAS])
    assert (c.offer_name, c.price_type, c.end_date) == ("Octopus Fissa 12M Gas", "fixed", date(2026, 12, 31))


async def test_contract_ignores_future_agreements_when_none_is_active(octo):
    provider, kraken, supplies = octo
    data = load("contract_ga_agreement_only.json")
    for edge in data["data"]["account"]["properties"][0]["gasSupplyPoints"][0]["agreements"]["edges"]:
        edge["node"]["isActive"] = False
    kraken.gas_contract = [data]
    c = await provider.async_fetch_contract(supplies[Utility.GAS])
    assert (c.offer_name, c.end_date) == ("Octopus Fissa 12M Gas", date(2026, 12, 31))


async def test_lost_electricity_contract_from_the_latest_agreement(octo):
    # Review Focus 4: LOST point without product.
    provider, kraken, supplies = octo
    c = await provider.async_fetch_contract(supplies[Utility.ELECTRICITY])
    assert c.offer_name == "Octopus Fissa 12M Luce"
    assert (c.price_type, c.unit_price, c.fixed_fee_monthly, c.unit) == ("fixed", 0.115, 6.0, "kWh")
    assert c.end_date == date(2026, 9, 30)


async def test_unknown_product_type_has_no_price_type(octo):
    provider, kraken, supplies = octo
    data = load("contract_ga.json")
    point = data["data"]["account"]["properties"][0]["gasSupplyPoints"][0]
    point["product"]["params"]["productType"] = "SOMETHING_NEW"
    kraken.gas_contract = [data]
    c = await provider.async_fetch_contract(supplies[Utility.GAS])
    assert (c.price_type, c.unit_price, c.price_spread) == (None, None, None)
    assert c.fixed_fee_monthly == 7.0


async def test_contract_for_a_missing_point_is_provider_error(octo):
    provider, kraken, supplies = octo
    kraken.gas_contract = [{"data": {"account": {"properties": []}}}]
    with pytest.raises(ProviderError):
        await provider.async_fetch_contract(supplies[Utility.GAS])


async def test_paid_bills_per_ledger(octo):
    provider, kraken, supplies = octo
    ee = await provider.async_fetch_bill(supplies[Utility.ELECTRICITY])
    assert (ee.amount, ee.currency, ee.issue_date, ee.due_date, ee.status) == (
        65.01, "EUR", date(2026, 10, 8), date(2026, 10, 28), BillStatus.PAID)
    assert last_call(kraken, "bills") == {"accountNumber": "A-00000000", "ledgerNumber": "L-EE-00000000"}
    ga = await provider.async_fetch_bill(supplies[Utility.GAS])
    assert (ga.amount, ga.due_date, ga.status) == (22.21, date(2026, 12, 2), BillStatus.PAID)


@pytest.mark.parametrize("now,status", [
    ("2026-11-29 12:00:00+00:00", BillStatus.UNPAID),
    ("2026-12-02 20:00:00+00:00", BillStatus.UNPAID),   # due today (HA time zone)
    ("2026-12-03 20:00:00+00:00", BillStatus.OVERDUE),
])
async def test_unpaid_then_overdue(octo, freezer, now, status):
    # Review Focus 5.
    provider, kraken, supplies = octo
    kraken.bills["L-GA-00000000"] = [load("bill_ga_unpaid.json")]
    freezer.move_to(now)
    bill = await provider.async_fetch_bill(supplies[Utility.GAS])
    assert (bill.amount, bill.status) == (22.21, status)


# The debt position's expectedAmount also holds the balance still open when the
# bill was issued (seen on the real API, 2026-12-11: 46,30 for a bill of 24,09
# while the previous one, 22,21, was being paid). The bill is its charges minus
# its credits.


async def test_bill_amount_is_charges_minus_credits_not_the_expected_amount(octo):
    provider, kraken, supplies = octo
    unpaid = load("bill_ga_unpaid.json")
    node = unpaid["data"]["account"]["bills"]["edges"][0]["node"]
    node.update({"issuedDate": "2026-12-11", "fromDate": "2026-11-01", "toDate": "2026-11-30"})
    node["documentDebtPosition"].update({"dueDate": "2026-12-31", "expectedAmount": 4630, "remainingAmount": 2409})
    kraken.bills["L-GA-00000000"] = [unpaid]
    totals = load("bill_ga_totals.json")
    totals["data"]["account"]["bills"]["edges"][0]["node"].update(
        {"issuedDate": "2026-12-11", "totalCharges": {"grossTotal": 4630}, "totalCredits": {"grossTotal": 2221}})
    kraken.bill_totals["L-GA-00000000"] = [totals]

    bill = await provider.async_fetch_bill(supplies[Utility.GAS])

    assert (bill.amount, bill.due_date, bill.status) == (24.09, date(2026, 12, 31), BillStatus.UNPAID)


async def test_bill_totals_failure_keeps_dates_and_status_without_amount(octo, caplog):
    provider, kraken, supplies = octo
    kraken.bill_totals["L-GA-00000000"] = [kraken_error("KT-CT-7899", "An internal error occurred.")]
    with caplog.at_level(logging.DEBUG):
        bill = await provider.async_fetch_bill(supplies[Utility.GAS])
    assert (bill.amount, bill.issue_date, bill.due_date, bill.status) == (
        None, date(2026, 11, 12), date(2026, 12, 2), BillStatus.PAID)
    assert "L-GA" not in caplog.text and "A-0000" not in caplog.text


@pytest.mark.parametrize("change", [
    {"issuedDate": "2026-12-11"},                 # another bill than the one with the position
    {"totalCharges": None},
    {"totalCredits": None},
    {"totalCharges": {"grossTotal": "x"}},
])
async def test_unusable_bill_totals_give_no_amount(octo, change):
    provider, kraken, supplies = octo
    totals = load("bill_ga_totals.json")
    totals["data"]["account"]["bills"]["edges"][0]["node"].update(change)
    kraken.bill_totals["L-GA-00000000"] = [totals]
    bill = await provider.async_fetch_bill(supplies[Utility.GAS])
    assert bill.amount is None and bill.status is BillStatus.PAID


async def test_no_bill_is_unknown(octo):
    provider, kraken, supplies = octo
    kraken.bills["L-GA-00000000"] = [load("bill_none.json")]
    bill = await provider.async_fetch_bill(supplies[Utility.GAS])
    assert (bill.amount, bill.currency, bill.issue_date, bill.due_date, bill.status) == (
        None, "EUR", None, None, BillStatus.UNKNOWN)


async def test_other_bill_type_is_unknown_with_its_dates(octo):
    provider, kraken, supplies = octo
    kraken.bills["L-GA-00000000"] = [load("bill_ga_other_type.json")]
    bill = await provider.async_fetch_bill(supplies[Utility.GAS])
    assert (bill.amount, bill.issue_date, bill.due_date, bill.status) == (
        None, date(2026, 11, 12), None, BillStatus.UNKNOWN)


async def test_bill_without_ledger_is_provider_error(octo):
    provider, kraken, supplies = octo
    from dataclasses import replace

    supply = replace(supplies[Utility.GAS], private_ref={**supplies[Utility.GAS].private_ref, "ledger_number": None})
    with pytest.raises(ProviderError):
        await provider.async_fetch_bill(supply)


@pytest.mark.parametrize("remaining", [None, -500])
async def test_unknown_remainder_is_unknown_status(octo, remaining):
    provider, kraken, supplies = octo
    data = load("bill_ga_unpaid.json")
    data["data"]["account"]["bills"]["edges"][0]["node"]["documentDebtPosition"]["remainingAmount"] = remaining
    kraken.bills["L-GA-00000000"] = [data]
    bill = await provider.async_fetch_bill(supplies[Utility.GAS])
    assert (bill.amount, bill.due_date, bill.status) == (22.21, date(2026, 12, 2), BillStatus.UNKNOWN)


async def test_end_date_uses_rome_time_not_the_ha_time_zone(hass, octo):
    provider, kraken, supplies = octo
    await hass.config.async_set_time_zone("Asia/Tokyo")  # 2026-12-31T23:00Z is Jan 1 there
    c = await provider.async_fetch_contract(supplies[Utility.GAS])
    assert c.end_date == date(2026, 12, 31)


async def test_gas_earlier_estimated_reading_is_flagged(octo):
    provider, kraken, supplies = octo
    data = load("gas_readings.json")
    data["data"]["gasMeterReadings"]["edges"][1]["node"]["readingType"] = "ESTIMATED"
    kraken.gas_readings = [data]
    c = await provider.async_fetch_consumption(supplies[Utility.GAS])
    assert (c.value, c.estimated) == (10.0, True)


async def test_electricity_period_is_the_rome_date_of_the_earlier_reading(octo):
    provider, kraken, supplies = octo
    data = load("measurements_ee.json")
    edges = data["data"]["property"]["measurements"]["edges"]
    edges[0]["node"]["readAt"] = "2026-09-29T22:00:00+00:00"  # midnight Sep 30 in Rome
    edges[1]["node"]["readAt"] = "2026-09-30T22:00:00+00:00"
    kraken.measurements = [data]
    c = await provider.async_fetch_consumption(supplies[Utility.ELECTRICITY])
    assert (c.value, c.period) == (5.139, "2026-09-30")


# --- diagnostic logging -----------------------------------------------------------

from datetime import datetime as _datetime  # noqa: E402


def _epoch(text: str, days: float = 0) -> int:
    return int(_datetime.fromisoformat(text).timestamp() + days * 86400)


def octopus_messages(caplog, level=logging.DEBUG):
    return [r.getMessage() for r in caplog.records
            if r.name == octopus_module.__name__ and r.levelno >= level]


async def test_token_renewal_logs_rotation_and_lifetime(hass, aioclient_mock, freezer, caplog):
    freezer.move_to(NOW)
    caplog.set_level(logging.DEBUG, logger=octopus_module.__name__)
    kraken = install(aioclient_mock)
    kraken.login = [{"data": {"obtainKrakenToken": {
        "token": "jwt-1", "refreshToken": "rt-a", "refreshExpiresIn": _epoch(NOW, 7)}}}]
    kraken.refresh = [{"data": {"obtainKrakenToken": {
        "token": "jwt-2", "refreshToken": "rt-a", "refreshExpiresIn": _epoch(NOW, 6.96)}}}]
    provider = make_provider(hass)
    await provider.async_validate()
    provider._token = None  # force a renewal with the refresh token
    await provider.async_validate()
    renewals = [m for m in octopus_messages(caplog) if "refresh token changed" in m]
    assert renewals == [
        "Octopus: token obtained (refresh token changed: yes, refresh token expires in 7.0 days)",
        "Octopus: token obtained (refresh token changed: no, refresh token expires in 7.0 days)",
    ]


async def test_missing_refresh_lifetime_is_logged_as_unknown(hass, aioclient_mock, caplog):
    caplog.set_level(logging.DEBUG, logger=octopus_module.__name__)
    kraken = install(aioclient_mock)
    kraken.login = [{"data": {"obtainKrakenToken": {"token": "jwt-1", "refreshToken": "rt-a"}}}]
    await make_provider(hass).async_validate()
    assert any("expires in unknown" in m for m in octopus_messages(caplog))


async def test_both_token_mutations_ask_for_the_refresh_lifetime():
    assert "refreshExpiresIn" in octopus_module.LOGIN_MUTATION
    assert "refreshExpiresIn" in octopus_module.REFRESH_TOKEN_MUTATION


async def test_rejected_refresh_logs_the_code_at_warning(hass, aioclient_mock, caplog):
    caplog.set_level(logging.DEBUG, logger=octopus_module.__name__)
    kraken = install(aioclient_mock)
    kraken.refresh = [kraken_error("KT-CT-1135", "Please make sure the refresh token is correct.")]
    with pytest.raises(ProviderAuthError):
        await make_provider(hass, {"email": "test@example.com", "refresh_token": "rt-old"}).async_validate()
    warnings = octopus_messages(caplog, logging.WARNING)
    assert len(warnings) == 1 and "KT-CT-1135" in warnings[0]
    assert "refresh token is correct" not in caplog.text


@pytest.mark.parametrize("kind,code", [("login", "KT-CT-7899"), ("accounts", "KT-CT-7899"),
                                       ("accounts", "KT-CT-1124")])
async def test_transient_errors_log_the_code_at_debug(hass, aioclient_mock, caplog, kind, code):
    caplog.set_level(logging.DEBUG, logger=octopus_module.__name__)
    kraken = install(aioclient_mock)
    setattr(kraken, kind, [kraken_error(code, "An internal error occurred for A-00000000.")])
    with pytest.raises(ProviderError):
        await make_provider(hass).async_validate()
    assert any(code in m for m in octopus_messages(caplog))
    assert octopus_messages(caplog, logging.WARNING) == []
    assert "A-00000000" not in caplog.text


async def test_logs_never_contain_ids_tokens_or_email(hass, aioclient_mock, freezer, caplog):
    freezer.move_to(NOW)
    caplog.set_level(logging.DEBUG)
    kraken = install(aioclient_mock)
    kraken.supply_points = [load("supply_points_two_properties.json")]
    kraken.accounts = [kraken_error("KT-CT-1124", "Token for test@example.com expired."), load("accounts.json")]
    provider = make_provider(hass)
    await provider.async_validate()
    for supply in await provider.async_list_supplies():
        for fetch in (provider.async_fetch_consumption, provider.async_fetch_contract, provider.async_fetch_bill):
            try:
                await fetch(supply)
            except ProviderError:
                pass
    kraken.refresh = [kraken_error("KT-CT-1134", "Refresh token rt-refreshed-1 expired.")]
    provider._token = None
    with pytest.raises(ProviderAuthError):
        await provider.async_validate()
    assert octopus_messages(caplog)
    text = "\n".join(r.getMessage() for r in caplog.records)
    for secret in [*OCTOPUS_FIXTURE_SECRETS, "jwt-", "700001", "700002", "Test@Example"]:
        assert secret not in text, secret
