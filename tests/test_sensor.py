"""Sensors, end to end with the NeN provider and a mocked backend."""

import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import DOMAIN

from .helpers import entity_id, unique_ids
from .nen_helpers import NEN_FIXTURE_SECRETS, install_fake_cognito, mock_backend, rejected

NEN_DATA = {"provider": "nen", "username": "test@example.com", "password": "pw"}


async def setup_nen(hass, aioclient_mock, monkeypatch, home_contexts="home_contexts.json"):
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock, home_contexts=home_contexts)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="nen_test@example.com", data=NEN_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def nen_closed_entry(hass, aioclient_mock, monkeypatch):
    return await setup_nen(hass, aioclient_mock, monkeypatch)


def summary_states(hass, entry):
    return [hass.states.get(entity_id(hass, u)) for u in unique_ids(hass, entry) if u.endswith("_summary")]


async def test_closed_account_creates_closed_summaries(hass, nen_closed_entry):
    states = summary_states(hass, nen_closed_entry)
    assert len(states) == 2
    assert {s.state for s in states} == {"closed"}
    assert {s.attributes["supply_label"] for s in states} == {"NeN Electricity", "NeN Gas"}
    assert all(s.attributes["contract_version"] == 1 for s in states)


async def test_no_pii_in_any_attribute_or_state(hass, nen_closed_entry, aioclient_mock):
    from .dimensione_helpers import DIMENSIONE_FIXTURE_SECRETS
    from .test_provider_dimensione import _setup_entry

    await _setup_entry(hass, aioclient_mock)  # Dimensione next to NeN: both are checked below
    states = hass.states.async_all("sensor")
    assert any("dimensione" in s.entity_id for s in states)
    for st in states:
        dumped = json.dumps({"state": st.state, "attrs": dict(st.attributes), "id": st.entity_id}, default=str)
        for secret in (*NEN_FIXTURE_SECRETS, *DIMENSIONE_FIXTURE_SECRETS):
            assert secret not in dumped, (st.entity_id, secret)


async def test_internet_value_sensors(hass, aioclient_mock):
    from .test_provider_dimensione import _setup_entry

    entry = await _setup_entry(hass, aioclient_mock)
    ids = unique_ids(hass, entry)
    suffixes = sorted(u.split("internet-70001_")[1] for u in ids)
    assert suffixes == ["last_bill_amount", "monthly_fee", "summary"]
    fee = hass.states.get(entity_id(hass, "dimensione_4400017_internet-70001_monthly_fee"))
    assert float(fee.state) == 26.9 and fee.attributes["unit_of_measurement"] == "€"
    assert hass.states.get(entity_id(hass, "dimensione_4400017_internet-70001_last_bill_amount")) is not None


async def test_energy_supplies_get_no_internet_sensor(hass, nen_closed_entry, octopus_entry):
    for entry in (nen_closed_entry, octopus_entry):
        assert not any(u.endswith("_monthly_fee") for u in unique_ids(hass, entry))


async def test_energy_entity_ids_unchanged(hass, nen_closed_entry):
    assert unique_ids(hass, nen_closed_entry) == [
        "nen_test@example.com_sub-ee-1_last_consumption",
        "nen_test@example.com_sub-ee-1_monthly_installment",
        "nen_test@example.com_sub-ee-1_summary",
        "nen_test@example.com_sub-ee-1_unit_price",
        "nen_test@example.com_sub-ga-1_last_bill_amount",
        "nen_test@example.com_sub-ga-1_last_consumption",
        "nen_test@example.com_sub-ga-1_monthly_installment",
        "nen_test@example.com_sub-ga-1_summary",
        "nen_test@example.com_sub-ga-1_unit_price",
    ]


async def test_value_sensors(hass, nen_closed_entry):
    prefix = "nen_test@example.com"
    gas_bill = hass.states.get(entity_id(hass, f"{prefix}_sub-ga-1_last_bill_amount"))
    assert float(gas_bill.state) == 84.10 and gas_bill.attributes["unit_of_measurement"] == "€"
    gas_cons = hass.states.get(entity_id(hass, f"{prefix}_sub-ga-1_last_consumption"))
    assert float(gas_cons.state) == 12.21 and gas_cons.attributes["unit_of_measurement"] == "m³"
    ee_cons = hass.states.get(entity_id(hass, f"{prefix}_sub-ee-1_last_consumption"))
    assert float(ee_cons.state) == 0.0
    price = hass.states.get(entity_id(hass, f"{prefix}_sub-ee-1_unit_price"))
    assert float(price.state) == 0.4265 and price.attributes["unit_of_measurement"] == "€/kWh"


async def test_missing_field_creates_no_sensor(hass, nen_closed_entry):
    ids = unique_ids(hass, nen_closed_entry)
    assert "nen_test@example.com_sub-ee-1_last_bill_amount" not in ids  # no electricity bill
    assert "nen_test@example.com_sub-ga-1_last_bill_amount" in ids


async def test_unique_ids_stable_across_refresh(hass, aioclient_mock, monkeypatch):
    entry = await setup_nen(hass, aioclient_mock, monkeypatch, home_contexts="home_contexts_two_homes.json")
    before = unique_ids(hass, entry)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert unique_ids(hass, entry) == before and len(before) == len(set(before))
    devices = {s.attributes["supply_label"] for s in summary_states(hass, entry)}
    assert devices == {"NeN Electricity", "NeN Electricity 2"}


async def test_rejected_credentials_show_auth_required(hass, nen_closed_entry, monkeypatch):
    coordinator = nen_closed_entry.runtime_data
    install_fake_cognito(monkeypatch, error=rejected())
    coordinator.provider._token = None  # force a new login
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    states = summary_states(hass, nen_closed_entry)
    assert {s.state for s in states} == {"auth_required"}
    assert all(s.attributes["contract"] is not None for s in states)


async def test_sensors_created_when_consumption_fails_at_startup(hass, aioclient_mock, monkeypatch):
    install_fake_cognito(monkeypatch)
    mock_backend(aioclient_mock, fail_ee_consumption=True)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="nen_test@example.com", data=NEN_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ids = unique_ids(hass, entry)
    assert "nen_test@example.com_sub-ee-1_last_consumption" in ids
    price = hass.states.get(entity_id(hass, "nen_test@example.com_sub-ee-1_unit_price"))
    assert float(price.state) == 0.4265 and price.attributes["unit_of_measurement"] == "€/kWh"


async def test_summary_unavailable_after_failed_update(hass, nen_closed_entry, aioclient_mock):
    from .nen_helpers import API

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/profile/home-contexts", status=500)
    await nen_closed_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert {s.state for s in summary_states(hass, nen_closed_entry)} == {"unavailable"}


async def test_auth_required_clears_after_recovery(hass, nen_closed_entry, monkeypatch):
    coordinator = nen_closed_entry.runtime_data
    install_fake_cognito(monkeypatch, error=rejected())
    coordinator.provider._token = None
    await coordinator.async_refresh()
    install_fake_cognito(monkeypatch)
    coordinator.provider._token = None
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert {s.state for s in summary_states(hass, nen_closed_entry)} == {"closed"}


async def test_device_names_are_translated(hass, aioclient_mock, monkeypatch):
    from homeassistant.helpers import device_registry as dr

    entry = await setup_nen(hass, aioclient_mock, monkeypatch, home_contexts="home_contexts_two_homes.json")
    names = sorted(d.name for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id))
    assert names == ["NeN Electricity", "NeN Electricity 2"]  # test language is English


async def test_device_names_in_italian(hass, aioclient_mock, monkeypatch):
    from homeassistant.helpers import device_registry as dr

    hass.config.language = "it"
    entry = await setup_nen(hass, aioclient_mock, monkeypatch)
    names = sorted(d.name for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id))
    assert names == ["NeN Gas", "NeN Luce"]


async def test_nen_contract_has_no_price_type_or_spread(hass, nen_closed_entry):
    for st in summary_states(hass, nen_closed_entry):
        contract = st.attributes["contract"]
        assert contract["price_type"] is None and contract["price_spread"] is None


OCTOPUS_DATA = {"provider": "octopus", "email": "test@example.com", "refresh_token": "rt-stored"}


@pytest.fixture
async def octopus_entry(hass, aioclient_mock, freezer):
    from .octopus_helpers import install

    freezer.move_to("2026-11-29 12:00:00+00:00")
    install(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="octopus_a-00000000", data=OCTOPUS_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_octopus_entry_exposes_no_ids(hass, octopus_entry):
    from .octopus_helpers import OCTOPUS_FIXTURE_SECRETS

    states = hass.states.async_all("sensor")
    assert states
    secrets = [*OCTOPUS_FIXTURE_SECRETS, "700001", "800001", "jwt-", "rt-stored"]
    for st in states:
        dumped = json.dumps({"state": st.state, "attrs": dict(st.attributes)}, default=str)
        for secret in secrets:
            assert secret not in dumped, (st.entity_id, secret)


async def test_octopus_summaries(hass, octopus_entry):
    by_label = {s.attributes["supply_label"]: s for s in summary_states(hass, octopus_entry)}
    assert by_label["Octopus Gas"].state == "ok"
    assert by_label["Octopus Electricity"].state == "closed"
    gas_contract = by_label["Octopus Gas"].attributes["contract"]
    assert (gas_contract["price_type"], gas_contract["price_spread"], gas_contract["unit"]) == ("fixed", None, "Smc")
    assert dict(octopus_entry.data)["refresh_token"] == "rt-refreshed-1"


async def test_unit_price_uses_the_contract_unit(hass, octopus_entry):
    # Octopus gas is priced per Smc while meter readings are in m³.
    gas_price = [
        hass.states.get(entity_id(hass, u))
        for u in unique_ids(hass, octopus_entry)
        if u.endswith("_unit_price") and "gas-" in u
    ]
    assert len(gas_price) == 1
    assert gas_price[0].attributes["unit_of_measurement"] == "€/Smc"
