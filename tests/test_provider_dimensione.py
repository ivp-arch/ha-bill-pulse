"""Dimensione provider adapter: login with a one-time code, internet line, contract and bills."""

import json
import logging
from datetime import date, timedelta

import pytest
from homeassistant import config_entries
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import DOMAIN
from custom_components.bill_pulse.diagnostics import async_get_config_entry_diagnostics
from custom_components.bill_pulse.models import BillStatus, NextBill, SupplyStatus, Utility
from custom_components.bill_pulse.providers import PROVIDERS
from custom_components.bill_pulse.providers import dimensione_api as api
from custom_components.bill_pulse.providers.base import (
    AuthField,
    BlockNotSupported,
    OtpRejected,
    Provider,
    ProviderAuthError,
    ProviderError,
)
from custom_components.bill_pulse.providers.dimensione import DimensioneProvider

from .dimensione_helpers import (
    CODE,
    DIMENSIONE_FIXTURE_SECRETS,
    EMAIL,
    PASSWORD,
    install,
    load,
    new_session,
)
from .helpers import unique_ids

LOGGER = "custom_components.bill_pulse"
TS_CODE = "4400017"  # fake selected customer code of the fixtures


def make_provider(hass, credentials=None):
    if credentials is None:
        credentials = {"email": f" {EMAIL} ", "password": PASSWORD}
    return DimensioneProvider(new_session(hass), dict(credentials))


async def signed_in(hass):
    """A provider after a full login, and its stored credentials."""
    provider = make_provider(hass)
    await provider.async_start_login()
    await provider.async_complete_login(CODE)
    return provider, provider.stored_credentials()


async def restored(hass):
    """A provider built from stored credentials, as the integration does at setup."""
    _, stored = await signed_in(hass)
    return make_provider(hass, json.loads(json.dumps(stored)))


def dashboard(**changes):
    props = load("dashboard.json")
    props.update(changes)
    return props


def service(**changes):
    return {**load("dashboard.json")["services"][0], **changes}


def invoice(**changes):
    return {**load("dashboard.json")["invoices_data"]["invoices"][0], **changes}


def page(props):
    return {"component": "Dashboard", "props": props, "url": "/dashboard", "version": "0123456789abcdef0123456789abcdef",
            "clearHistory": False, "encryptHistory": False}


# --- interface ------------------------------------------------------------------------


def test_registered_with_its_fields():
    assert PROVIDERS["dimensione"] is DimensioneProvider
    assert DimensioneProvider.NAME == "Dimensione"
    assert DimensioneProvider.AUTH_FIELDS == (AuthField("email", False), AuthField("password", True))
    assert DimensioneProvider.POLL_INTERVAL == timedelta(hours=1)
    assert DimensioneProvider.OWN_SESSION is True
    assert DimensioneProvider.OTP is True


async def test_base_provider_has_no_code_login():
    from .conftest import FakeProvider

    assert Provider.OTP is False
    provider = FakeProvider(None, {})
    with pytest.raises(NotImplementedError):
        await provider.async_start_login()
    with pytest.raises(NotImplementedError):
        await provider.async_complete_login("123456")


# --- login ----------------------------------------------------------------------------


async def test_login_with_code_keeps_email_cookies_and_time_never_the_password(hass, aioclient_mock, freezer):
    freezer.move_to("2026-11-29 10:15:30+00:00")
    fake = install(aioclient_mock)
    provider = make_provider(hass)

    await provider.async_start_login()
    assert fake.paths() == ["GET /login", "POST /login", "GET /otp"]
    account = await provider.async_complete_login(CODE)

    assert account == TS_CODE
    assert fake.paths()[3:] == ["POST /otp", "GET /dashboard"]
    stored = provider.stored_credentials()
    assert set(stored) == {"email", "session_cookies", "signed_in_at"}
    assert stored["email"] == EMAIL
    assert stored["signed_in_at"] == "2026-11-29T10:15:30+00:00"
    session_value, xsrf_value = fake.issued[3]  # the answer to the right code
    assert stored["session_cookies"] == [
        {"name": api.SESSION_COOKIE, "value": session_value},
        {"name": api.XSRF_COOKIE, "value": xsrf_value},
    ]
    assert json.loads(json.dumps(stored)) == stored
    assert "password" not in provider._credentials
    assert PASSWORD not in json.dumps(stored)


async def test_wrong_code_keeps_the_password_for_a_new_login(hass, aioclient_mock):
    install(aioclient_mock)
    provider = make_provider(hass)
    await provider.async_start_login()
    with pytest.raises(OtpRejected):
        await provider.async_complete_login("000000")
    assert provider._credentials["password"] == PASSWORD

    await provider.async_start_login()
    assert await provider.async_complete_login(CODE) == TS_CODE


async def test_start_login_without_password_is_rejected(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, {"email": EMAIL})
    with pytest.raises(ProviderAuthError):
        await provider.async_start_login()
    assert fake.calls == []


async def test_stored_session_validates_without_login(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.calls.clear()

    assert await provider.async_validate() == TS_CODE
    # A client from stored cookies has no Inertia version yet: one refresh.
    assert [c for c in fake.paths() if c.endswith("/dashboard")][-1] == "GET /dashboard"
    assert not any("/login" in c or "/otp" in c for c in fake.paths())


@pytest.mark.parametrize("code", [None, "", "  ", ["4400017"], {"x": 1}, True])
async def test_missing_customer_code_is_transient(hass, aioclient_mock, code):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    props = dashboard()
    if code is None:
        del props["selected_ts_code"]
    else:
        props["selected_ts_code"] = code
    fake.overrides["/dashboard"] = [page(props)]
    with pytest.raises(ProviderError) as err:
        await provider.async_validate()
    assert not isinstance(err.value, ProviderAuthError)


async def test_numeric_customer_code_is_a_string(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(selected_ts_code=4400017))]
    assert await provider.async_validate() == TS_CODE


async def test_account_id_without_a_line(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[]))]
    assert await provider.async_validate() == TS_CODE


async def test_no_stored_session_is_refused_without_requests(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = make_provider(hass, {"email": EMAIL, "session_cookies": [], "signed_in_at": None})
    with pytest.raises(ProviderAuthError):
        await provider.async_validate()
    with pytest.raises(ProviderAuthError):
        await provider.async_list_supplies()
    assert fake.calls == []


async def test_expired_session_logs_its_age_in_days_once_and_raises(hass, aioclient_mock, freezer, caplog):
    freezer.move_to("2026-11-29 10:00:00+00:00")
    fake = install(aioclient_mock)
    provider = await restored(hass)
    await provider.async_validate()  # the restored client learns the Inertia version
    freezer.move_to("2026-12-02 22:00:00+00:00")
    fake.expire_all()
    fake.calls.clear()
    caplog.set_level(logging.DEBUG, logger=LOGGER)

    with pytest.raises(ProviderAuthError):
        await provider.async_list_supplies()

    assert fake.paths() == ["GET /dashboard"]  # no silent login, no retry loop
    lines = [r.getMessage() for r in caplog.records if "session refused after" in r.getMessage()]
    assert lines == ["Dimensione: session refused after 3.5 days"]


async def test_expired_session_without_a_sign_in_time(hass, aioclient_mock, caplog):
    fake = install(aioclient_mock)
    _, stored = await signed_in(hass)
    provider = make_provider(hass, {**stored, "signed_in_at": "not a date"})
    fake.expire_all()
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    with pytest.raises(ProviderAuthError):
        await provider.async_validate()
    assert "Dimensione: session refused, age unknown" in caplog.text


# --- supplies -------------------------------------------------------------------------


async def test_one_internet_line(hass, aioclient_mock):
    install(aioclient_mock)
    provider = await restored(hass)
    [supply] = await provider.async_list_supplies()
    assert supply.key == "internet-70001"
    assert supply.utility is Utility.INTERNET
    assert supply.status is SupplyStatus.ACTIVE
    assert supply.provider == "dimensione"
    assert supply.label == "Dimensione Internet"
    assert supply.index == 1
    assert supply.private_ref == {"contract_id": "70001", "order_id": "80001"}


async def test_consumption_not_supported(hass, aioclient_mock):
    install(aioclient_mock)
    provider = await restored(hass)
    [supply] = await provider.async_list_supplies()
    with pytest.raises(BlockNotSupported):
        await provider.async_fetch_consumption(supply)


async def test_one_dashboard_read_per_update(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    await provider.async_validate()  # the restored client learns the Inertia version
    for _ in range(2):  # two update cycles
        fake.calls.clear()
        [supply] = await provider.async_list_supplies()
        await provider.async_fetch_contract(supply)
        await provider.async_fetch_bill(supply)
        assert [c for c in fake.paths() if c == "GET /dashboard"] == ["GET /dashboard"]
        assert not any(p in c for c in fake.paths() for p in ("/fatture", "/servizi"))


async def test_only_fixed_lines_with_an_id(hass, aioclient_mock, caplog):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[
        service(type="voip", contract_id=1),
        service(contract_id=None),
        service(contract_id={"id": "secret-id-dict"}),
        service(contract_id=["secret-id-list"]),
        service(contract_id=True),
        service(contract_id=70.5),
        "garbage",
        service(),
    ]))]
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    [supply] = await provider.async_list_supplies()
    assert supply.key == "internet-70001"
    assert "secret-id" not in caplog.text
    lines = [r.getMessage() for r in caplog.records if "without a usable id" in r.getMessage()]
    assert len(lines) == 5
    assert set(lines) == {"Dimensione: fixed line without a usable id skipped"}


@pytest.mark.parametrize("order_id", [{"x": 1}, ["x"], True, 1.5, None])
async def test_odd_order_id_is_left_out(hass, aioclient_mock, order_id):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[service(order_id=order_id)]))]
    [supply] = await provider.async_list_supplies()
    assert supply.private_ref == {"contract_id": "70001", "order_id": None}


async def test_text_id_is_kept(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[service(contract_id=" 70009 ", order_id="80009")]))]
    [supply] = await provider.async_list_supplies()
    assert supply.key == "internet-70009"
    assert supply.private_ref == {"contract_id": "70009", "order_id": "80009"}


async def test_no_service_list_is_transient(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=None))]
    with pytest.raises(ProviderError):
        await provider.async_list_supplies()


async def test_unknown_state_is_closed_and_logged_without_its_value(hass, aioclient_mock, caplog):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[
        service(state="weird-state-xyz"), service(contract_id=70002, state="closed"),
        service(contract_id=70003, state=["x-state"]), service(contract_id=70004, state={"k": "dict-state"}),
    ]))]
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    supplies = await provider.async_list_supplies()
    assert [s.status for s in supplies] == [SupplyStatus.CLOSED] * 4
    for value in ("weird-state-xyz", "x-state", "dict-state"):
        assert value not in caplog.text
    assert "Dimensione: line in an unknown state treated as closed" in caplog.text
    assert "Dimensione: line state closed treated as closed" in caplog.text


async def test_two_fixed_lines_bills_go_to_the_first(hass, aioclient_mock, caplog):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[
        service(contract_id=70010, order_id=80010, name="Seconda", contract_total_next_invoice=9.5),
        service(contract_id=70002, order_id=80002),
    ]))]
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    first, second = await provider.async_list_supplies()
    assert (first.key, first.label, first.index) == ("internet-70002", "Dimensione Internet", 1)
    assert (second.key, second.label, second.index) == ("internet-70010", "Dimensione Internet 2", 2)

    bill = await provider.async_fetch_bill(first)
    assert bill.issue_date == date(2026, 11, 1)
    other = await provider.async_fetch_bill(second)
    assert other.status is BillStatus.UNKNOWN and other.amount is None and other.issue_date is None
    assert other.next == NextBill(9.5, date(2026, 12, 1))  # its own forecast
    assert (await provider.async_fetch_contract(second)).offer_name == "Seconda"
    assert "Dimensione: 2 internet lines, invoices go to the first" in caplog.text


async def test_several_customer_codes_logged_once(hass, aioclient_mock, caplog):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    codes = load("dashboard.json")["ts_codes"] * 2
    fake.overrides["/dashboard"] = [page(dashboard(ts_codes=codes))]
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    await provider.async_list_supplies()
    await provider.async_list_supplies()
    lines = [r.getMessage() for r in caplog.records if "customer codes" in r.getMessage()]
    assert lines == ["Dimensione: 2 customer codes on this login, only the selected one is read"]


# --- contract -------------------------------------------------------------------------


async def test_contract(hass, aioclient_mock):
    install(aioclient_mock)
    provider = await restored(hass)
    [supply] = await provider.async_list_supplies()
    contract = await provider.async_fetch_contract(supply)
    assert contract.offer_name == "Fibra Finta 1000"
    assert contract.fixed_fee_monthly == 26.9
    assert contract.unit_price is None
    assert contract.monthly_installment is None
    assert contract.annual_cap is None
    assert contract.end_date is None
    assert contract.unit is None
    assert contract.price_type is None
    assert contract.price_spread is None


async def test_fee_not_monthly_is_null_with_a_debug_line(hass, aioclient_mock, caplog):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[service(billing_period="3", monthly_price="80,70")]))]
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    [supply] = await provider.async_list_supplies()
    contract = await provider.async_fetch_contract(supply)
    assert contract.fixed_fee_monthly is None
    assert contract.offer_name == "Fibra Finta 1000"
    assert "Dimensione: billing period 3 is not monthly, no monthly fee" in caplog.text


async def test_dirty_fee(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[service(monthly_price="29,90", billing_period=1)]))]
    [supply] = await provider.async_list_supplies()
    assert (await provider.async_fetch_contract(supply)).fixed_fee_monthly == 29.9


async def test_line_gone_from_the_dashboard_is_transient(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    [supply] = await provider.async_list_supplies()
    fake.overrides["/dashboard"] = [page(dashboard(services=[]))]
    await provider.async_list_supplies()
    with pytest.raises(ProviderError):
        await provider.async_fetch_contract(supply)
    with pytest.raises(ProviderError):
        await provider.async_fetch_bill(supply)


# --- bill -----------------------------------------------------------------------------


async def test_last_bill_and_next_bill(hass, aioclient_mock):
    install(aioclient_mock)
    provider = await restored(hass)
    [supply] = await provider.async_list_supplies()
    bill = await provider.async_fetch_bill(supply)
    assert bill.amount == 26.9
    assert bill.currency == "EUR"
    assert bill.issue_date == date(2026, 11, 1)
    assert bill.due_date == date(2026, 11, 16)
    assert bill.status is BillStatus.PAID  # is_due is true on paid bills: is_paid wins
    assert bill.next == NextBill(26.9, date(2026, 12, 1))


async def test_invoices_out_of_order_latest_by_date(hass, aioclient_mock):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    invoices = [
        invoice(date="2026-10-01", amount=10),
        invoice(date="2026-12-01T00:00:00.000000Z", due_date="2026-12-16T00:00:00.000000Z", amount=30),
        invoice(date="2026-11-01", amount=20),
        invoice(type="nota_credito", date="2027-01-01", amount=-5),
        invoice(date="not a date", amount=99),
        "garbage",
    ]
    fake.overrides["/dashboard"] = [page(dashboard(invoices_data={"invoices": invoices}))]
    [supply] = await provider.async_list_supplies()
    bill = await provider.async_fetch_bill(supply)
    assert (bill.amount, bill.issue_date, bill.due_date) == (30, date(2026, 12, 1), date(2026, 12, 16))


@pytest.mark.parametrize("invoices_data", [{"invoices": []}, None, {"invoices": "x"}, {}])
async def test_no_invoices_unknown_bill_with_next(hass, aioclient_mock, invoices_data):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(invoices_data=invoices_data))]
    [supply] = await provider.async_list_supplies()
    bill = await provider.async_fetch_bill(supply)
    assert (bill.amount, bill.issue_date, bill.due_date, bill.status) == (None, None, None, BillStatus.UNKNOWN)
    assert bill.next == NextBill(26.9, date(2026, 12, 1))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"recurring_next_date": "31/02/2026"}, NextBill(26.9, None)),
        ({"recurring_next_date": None, "contract_total_next_invoice": "27,5"}, NextBill(27.5, None)),
        ({"recurring_next_date": "2026-12-01"}, NextBill(26.9, None)),
        ({"recurring_next_date": None, "contract_total_next_invoice": None}, None),
    ],
)
async def test_next_bill_shapes(hass, aioclient_mock, changes, expected):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(services=[service(**changes)]))]
    [supply] = await provider.async_list_supplies()
    assert (await provider.async_fetch_bill(supply)).next == expected


@pytest.mark.parametrize(
    ("flags", "status"),
    [
        ({"is_paid": True, "is_due": True}, BillStatus.PAID),
        ({"is_paid": False, "is_due": True}, BillStatus.OVERDUE),
        ({"is_paid": False, "is_due": False}, BillStatus.UNPAID),
        ({"is_paid": False, "is_due": True, "payment_pending": True}, BillStatus.UNPAID),
        ({"is_paid": False, "is_due": True, "in_payment_order": True}, BillStatus.UNPAID),
        ({"is_paid": None, "is_due": True}, BillStatus.UNKNOWN),
    ],
)
async def test_bill_status(hass, aioclient_mock, flags, status):
    fake = install(aioclient_mock)
    provider = await restored(hass)
    fake.overrides["/dashboard"] = [page(dashboard(invoices_data={"invoices": [invoice(**flags)]}))]
    [supply] = await provider.async_list_supplies()
    assert (await provider.async_fetch_bill(supply)).status is status


# --- personal data --------------------------------------------------------------------


async def test_full_fetch_leaks_no_personal_data(hass, aioclient_mock, freezer, caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    fake = install(aioclient_mock)
    provider, stored = await signed_in(hass)
    supplies = await provider.async_list_supplies()
    results = []
    for supply in supplies:
        results += [supply, await provider.async_fetch_contract(supply), await provider.async_fetch_bill(supply)]
    fake.expire_all()
    with pytest.raises(ProviderAuthError):
        await provider.async_list_supplies()

    texts = {
        "models": repr(results),
        "logs": caplog.text,
        "stored": json.dumps({k: v for k, v in stored.items() if k != "session_cookies"}),
    }
    secrets = [s for s in DIMENSIONE_FIXTURE_SECRETS if s not in ("sess-", "xsrf-", "cliente@example.com")]
    for where, text in texts.items():
        for secret in secrets:
            assert secret not in text, (where, secret)
    # Cookies and the email are stored on purpose, but never logged or in the models.
    for secret in ("sess-", "xsrf-", EMAIL):
        assert secret not in texts["models"] + texts["logs"], secret
    assert set(stored) == {"email", "session_cookies", "signed_in_at"}
    assert {c["name"] for c in stored["session_cookies"]} == {api.SESSION_COOKIE, api.XSRF_COOKIE}


# --- in Home Assistant ----------------------------------------------------------------


async def _setup_entry(hass, aioclient_mock):
    install(aioclient_mock)
    _, stored = await signed_in(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=f"dimensione_{TS_CODE}", data={"provider": "dimensione", **json.loads(json.dumps(stored))}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entry_loads_from_stored_session(hass, aioclient_mock):
    entry = await _setup_entry(hass, aioclient_mock)
    assert entry.state is config_entries.ConfigEntryState.LOADED
    snap = entry.runtime_data.data["internet-70001"]
    assert snap.contract.data.fixed_fee_monthly == 26.9
    assert snap.bill.data.next == NextBill(26.9, date(2026, 12, 1))


async def test_entry_loads_when_the_contract_block_fails(hass, aioclient_mock):
    fake = install(aioclient_mock)
    _, stored = await signed_in(hass)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"dimensione_{TS_CODE}", data={"provider": "dimensione", **stored})
    entry.add_to_hass(hass)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(DimensioneProvider, "async_fetch_contract", _raise_provider_error)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert fake.calls
    # The sensor platform set up too: a failed contract block creates its internet value sensors
    # (the monthly fee), never consumption or unit price.
    ids = unique_ids(hass, entry)
    assert any(u.endswith("_monthly_fee") for u in ids)
    assert not any(u.endswith(("_last_consumption", "_unit_price", "_monthly_installment")) for u in ids)


async def _raise_provider_error(self, supply):
    raise ProviderError("down")


async def test_diagnostics_redact_the_session(hass, aioclient_mock):
    entry = await _setup_entry(hass, aioclient_mock)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    data = diag["entry"]["data"]
    assert data["session_cookies"] == "**REDACTED**"
    assert data["email"] == "**REDACTED**"
    dumped = json.dumps(diag, default=str)
    for secret in DIMENSIONE_FIXTURE_SECRETS:
        assert secret not in dumped, secret
