"""Config, reauth and options flows."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import CONF_ENERGY_PRICE, CONF_EXCLUDED, DOMAIN
from custom_components.bill_pulse.providers.base import ProviderAuthError

from .conftest import FAKE_DATA, TOKEN_DATA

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


async def test_nen_style_entry_stores_username_and_password(hass, registered_fake):
    result = await start_credentials(hass)
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "u@example.com", "password": "pw"})
    assert result["data"] == {"provider": "fake", "username": "u@example.com", "password": "pw"}


async def test_provider_decides_stored_credentials_on_create(hass, registered_token):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "faketoken"})
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "u@example.com", "password": "secret-pw"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"provider": "faketoken", "email": "u@example.com",
                              "refresh_token": "rt-from-login"}


async def test_reauth_stores_new_token_and_no_password(hass, registered_token):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="faketoken_account-1", data=TOKEN_DATA)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert list(result["data_schema"].schema) == ["password"]
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "secret-pw"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert dict(entry.data) == {"provider": "faketoken", "email": "u@example.com",
                                "refresh_token": "rt-from-login"}


async def _setup_token_entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="faketoken_account-1", data=TOKEN_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_reauth_on_loaded_entry_reloads_once_via_listener(hass, registered_token, caplog):
    entry = await _setup_token_entry(hass)
    coordinator = entry.runtime_data
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "secret-pw"})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert len(registered_token.instances) == 3  # setup, flow validation, one reload
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.runtime_data is not coordinator
    assert entry.data["refresh_token"] == "rt-from-login" and "password" not in entry.data
    assert "scheduling a reload" not in caplog.text


async def test_reauth_after_failed_setup_loads_entry(hass, registered_token):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="faketoken_account-1", data=TOKEN_DATA)
    entry.add_to_hass(hass)
    with patch.object(registered_token, "_check", side_effect=ProviderAuthError("rejected")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    result = next(iter(hass.config_entries.flow.async_progress()))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "secret-pw"})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.data["refresh_token"] == "rt-from-login"


async def test_reauth_on_loaded_entry_with_unchanged_data_reloads_once(hass, registered_token):
    class SameToken(registered_token):
        async def async_validate(self):
            self._credentials = {"email": self._credentials["email"], "refresh_token": "rt-old"}
            return "account-1"

    from custom_components.bill_pulse.providers import PROVIDERS
    PROVIDERS["faketoken"] = SameToken
    entry = await _setup_token_entry(hass)
    coordinator = entry.runtime_data
    result = await entry.start_reauth_flow(hass)
    await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "secret-pw"})
    await hass.async_block_till_done()
    assert dict(entry.data) == TOKEN_DATA
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.runtime_data is not coordinator
    assert len(registered_token.instances) == 3  # setup, validation, one reload


async def _setup_plenitude_like(hass, monkeypatch, options):
    from custom_components.bill_pulse.providers import PROVIDERS

    from .conftest import FakeProvider

    class PlenitudeLike(FakeProvider):
        KEY = "plenitude"
        NAME = "Eni Plenitude"

    monkeypatch.setitem(PROVIDERS, "plenitude", PlenitudeLike)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="plenitude_account-1",
                            data={**FAKE_DATA, "provider": "plenitude"}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_options_plenitude_energy_price_set_and_kept_with_exclusions(hass, monkeypatch):
    entry = await _setup_plenitude_like(hass, monkeypatch, {CONF_EXCLUDED: ["ga1"]})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert set(result["data_schema"].schema) == {CONF_EXCLUDED, CONF_ENERGY_PRICE}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_EXCLUDED: ["ga1"], CONF_ENERGY_PRICE: 0.1234})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {CONF_EXCLUDED: ["ga1"], CONF_ENERGY_PRICE: 0.1234}

    # The form suggests the saved price; leaving the field empty removes it.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    price_key = next(k for k in result["data_schema"].schema if k == CONF_ENERGY_PRICE)
    assert price_key.description == {"suggested_value": 0.1234}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_EXCLUDED: ["ga1"]})
    await hass.async_block_till_done()
    assert entry.options == {CONF_EXCLUDED: ["ga1"]}


async def test_options_energy_price_only_for_plenitude(hass, registered_fake):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert set(result["data_schema"].schema) == {CONF_EXCLUDED}


async def test_options_energy_price_bounded(hass, monkeypatch):
    import pytest
    from homeassistant.data_entry_flow import InvalidData

    entry = await _setup_plenitude_like(hass, monkeypatch, {})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(result["flow_id"], {CONF_ENERGY_PRICE: 5.01})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_ENERGY_PRICE: 5})
    assert result["type"] is FlowResultType.CREATE_ENTRY
