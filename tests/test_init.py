"""Setup, unload and translations."""

import json
from pathlib import Path

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import DOMAIN

from .conftest import FAKE_DATA, TOKEN_DATA

COMPONENT = Path("custom_components/bill_pulse")


async def test_setup_with_only_closed_supplies_and_unload(hass, registered_fake):
    registered_fake.all_closed = True
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert set(entry.runtime_data.data) == {"ee1", "ga1"}
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_rejected_credentials_at_setup_start_reauth(hass, registered_fake):
    registered_fake.list_auth_fail = True
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == SOURCE_REAUTH for f in flows)


def _keys(d, prefix=""):
    out = set()
    for k, v in d.items():
        out.add(prefix + k)
        if isinstance(v, dict):
            out |= _keys(v, prefix + k + ".")
    return out


def test_translations_aligned():
    strings = json.loads((COMPONENT / "strings.json").read_text())
    it = json.loads((COMPONENT / "translations/it.json").read_text())
    en = json.loads((COMPONENT / "translations/en.json").read_text())
    assert strings == it
    assert _keys(en) == _keys(it)


async def test_credentials_update_writes_entry_data_without_reload(hass, registered_token):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="faketoken_account-1", data=TOKEN_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    provider = registered_token.instances[-1]
    provider.on_credentials_update({"email": "u@example.com", "refresh_token": "rt-rotated"})
    await hass.async_block_till_done()
    assert dict(entry.data) == {"provider": "faketoken", "email": "u@example.com",
                                "refresh_token": "rt-rotated"}
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is coordinator
    assert len(registered_token.instances) == 1


async def test_options_change_still_reloads(hass, registered_token):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="faketoken_account-1", data=TOKEN_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    hass.config_entries.async_update_entry(entry, options={"excluded": ["ga1"]})
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not coordinator


# --- provider cache kept across restarts ---------------------------------------------


def _caching(registered_fake):
    class Caching(registered_fake):
        restored: list = []

        def cache_state(self):
            return {"months": {"ee1|2026-11": {"value": 1.0}}}

        def restore_cache(self, state):
            Caching.restored.append(state)

    from custom_components.bill_pulse.providers import PROVIDERS

    PROVIDERS["fake"] = Caching
    return Caching


async def test_provider_cache_is_saved_after_an_update(hass, registered_fake, hass_storage):
    _caching(registered_fake)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    stored = hass_storage[f"{DOMAIN}.cache.{entry.entry_id}"]
    assert stored["data"] == {"months": {"ee1|2026-11": {"value": 1.0}}}


async def test_provider_cache_is_restored_before_the_first_refresh(hass, registered_fake, hass_storage):
    caching = _caching(registered_fake)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    saved = {"months": {"ee1|2026-10": {"value": 2.0}}}
    hass_storage[f"{DOMAIN}.cache.{entry.entry_id}"] = {"version": 1, "minor_version": 1, "key": "x", "data": saved}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert caching.restored == [saved]


async def test_a_provider_without_cache_writes_no_store(hass, registered_fake, hass_storage):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.cache.{entry.entry_id}" not in hass_storage


async def test_provider_cache_is_removed_with_the_entry(hass, registered_fake, hass_storage):
    _caching(registered_fake)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.cache.{entry.entry_id}" not in hass_storage
