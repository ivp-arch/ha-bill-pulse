"""Setup, unload and translations."""

import json
from pathlib import Path

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import DOMAIN

from .conftest import FAKE_DATA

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
