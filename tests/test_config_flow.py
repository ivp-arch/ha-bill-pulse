"""Config, reauth and options flows."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import CONF_EXCLUDED, DOMAIN

from .conftest import FAKE_DATA

SETUP = "custom_components.bill_pulse.async_setup_entry"


async def start_credentials(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "fake"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "credentials"
    return result


async def test_user_flow_creates_entry(hass, registered_fake):
    result = await start_credentials(hass)
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "u@example.com", "password": "pw"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Fake"
    assert result["data"] == {"provider": "fake", "username": "u@example.com", "password": "pw"}
    assert result["result"].unique_id == "fake_account-1"


async def test_invalid_auth(hass, registered_fake):
    registered_fake.validate_mode = "auth"
    result = await start_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "u", "password": "bad"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_cannot_connect(hass, registered_fake):
    registered_fake.validate_mode = "connect"
    result = await start_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "u", "password": "pw"})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_duplicate_account_aborts(hass, registered_fake):
    MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA).add_to_hass(hass)
    result = await start_credentials(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "u", "password": "pw"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_reauth_updates_password(hass, registered_fake):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "new"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new" and entry.data["username"] == "u@example.com"


async def test_reauth_with_other_account_aborts(hass, registered_fake):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    registered_fake.validate_mode = "other_account"
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "new"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "unique_id_mismatch"
    assert entry.data["password"] == "old"


async def test_options_exclude_supply_and_keep_other_options(hass, registered_fake):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA,
                            options={"keep": "x"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_EXCLUDED: ["ga1"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {"keep": "x", CONF_EXCLUDED: ["ga1"]}
    assert set(entry.runtime_data.data) == {"ee1"}
