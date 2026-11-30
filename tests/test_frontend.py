"""The bundled card: served by the integration and registered as a dashboard resource."""

import json
import re
from pathlib import Path
from unittest.mock import patch

from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import DOMAIN

from .conftest import FAKE_DATA

PKG = Path(__file__).parent.parent / "custom_components" / "bill_pulse"
MANIFEST = json.loads((PKG / "manifest.json").read_text())
VERSION = MANIFEST["version"]
CARD_PATH = "/bill_pulse/bill-pulse-card.js"
CARD_URL = f"{CARD_PATH}?v={VERSION}"


def _entry(account="account-1"):
    return MockConfigEntry(domain=DOMAIN, unique_id=f"fake_{account}", data=FAKE_DATA)


async def _setup(hass, entry=None):
    entry = entry or _entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _lovelace(hass, config=None):
    assert await async_setup_component(hass, "lovelace", config or {})
    resources = hass.data[LOVELACE_DATA].resources
    await resources.async_get_info()
    return resources


def _items(resources):
    return [{"type": i["type"], "url": i["url"]} for i in resources.async_items()]


async def test_card_file_is_served(hass, hass_client, registered_fake):
    await _setup(hass)
    client = await hass_client()
    resp = await client.get(CARD_URL)
    assert resp.status == 200
    body = await resp.text()
    assert f'const CARD_VERSION = "{VERSION}";' in body
    assert 'customElements.get("bill-pulse-card")' in body


def test_card_version_matches_manifest():
    js = (PKG / "www" / "bill-pulse-card.js").read_text(encoding="utf-8")
    assert re.search(r'const CARD_VERSION = "([^"]+)";', js).group(1) == VERSION


def test_card_registers_its_element_only_once():
    js = (PKG / "www" / "bill-pulse-card.js").read_text(encoding="utf-8")
    define = js.index('customElements.define("bill-pulse-card"')
    guard = js.index('if (!customElements.get("bill-pulse-card"))')
    assert guard < define


def test_manifest_declares_frontend_dependencies():
    assert MANIFEST["dependencies"] == ["http"]
    assert MANIFEST["after_dependencies"] == ["frontend", "lovelace", "recorder"]


async def test_resource_created_once_in_storage_mode(hass, registered_fake):
    resources = await _lovelace(hass)
    await _setup(hass)
    assert _items(resources) == [{"type": "module", "url": CARD_URL}]


async def test_old_version_resource_is_updated_not_duplicated(hass, registered_fake):
    resources = await _lovelace(hass)
    await resources.async_create_item({"res_type": "module", "url": f"{CARD_PATH}?v=0.1.0"})
    await resources.async_create_item({"res_type": "module", "url": "/local/other-card.js"})
    await _setup(hass)
    assert _items(resources) == [
        {"type": "module", "url": CARD_URL},
        {"type": "module", "url": "/local/other-card.js"},
    ]


async def test_two_entries_register_one_resource(hass, registered_fake):
    resources = await _lovelace(hass)
    await _setup(hass, _entry("account-1"))
    await _setup(hass, _entry("account-2"))
    assert _items(resources) == [{"type": "module", "url": CARD_URL}]


async def test_reload_keeps_one_resource(hass, registered_fake):
    resources = await _lovelace(hass)
    entry = await _setup(hass)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _items(resources) == [{"type": "module", "url": CARD_URL}]


async def test_resource_removed_only_with_the_last_entry(hass, registered_fake):
    resources = await _lovelace(hass)
    first = await _setup(hass, _entry("account-1"))
    second = await _setup(hass, _entry("account-2"))
    await hass.config_entries.async_remove(first.entry_id)
    await hass.async_block_till_done()
    assert _items(resources) == [{"type": "module", "url": CARD_URL}]
    await hass.config_entries.async_remove(second.entry_id)
    await hass.async_block_till_done()
    assert _items(resources) == []


async def test_yaml_resources_fall_back_to_extra_module_url(hass, registered_fake):
    await _lovelace(hass, {"lovelace": {"resource_mode": "yaml", "resources": []}})
    with patch("custom_components.bill_pulse.frontend.add_extra_js_url") as add_url:
        await _setup(hass)
    add_url.assert_called_with(hass, CARD_URL)


async def test_resource_registered_even_if_login_fails(hass, registered_fake):
    registered_fake.list_auth_fail = True
    resources = await _lovelace(hass)
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _items(resources) == [{"type": "module", "url": CARD_URL}]


async def test_resource_registered_even_if_provider_is_unreachable(hass, registered_fake):
    async def boom(self):
        from custom_components.bill_pulse.providers.base import ProviderError

        raise ProviderError("down")

    resources = await _lovelace(hass)
    with patch.object(registered_fake, "async_list_supplies", boom):
        entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _items(resources) == [{"type": "module", "url": CARD_URL}]


async def test_without_lovelace_setup_still_works(hass, registered_fake):
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED


async def test_resource_write_failure_does_not_fail_setup(hass, registered_fake, caplog):
    from homeassistant.exceptions import HomeAssistantError

    resources = await _lovelace(hass)
    for exc in (HomeAssistantError("store"), RuntimeError("store")):
        caplog.clear()
        with patch.object(type(resources), "async_create_item", side_effect=exc):
            entry = await _setup(hass, _entry(f"acc-{type(exc).__name__}"))
        assert entry.state is ConfigEntryState.LOADED
        warnings = [r for r in caplog.records if r.levelname == "WARNING" and r.name.startswith("custom_components.bill_pulse")]
        assert len(warnings) == 1
        assert "store" not in warnings[0].getMessage()
    assert _items(resources) == []


async def test_duplicate_resources_are_merged_into_one(hass, registered_fake):
    resources = await _lovelace(hass)
    await resources.async_create_item({"res_type": "module", "url": f"{CARD_PATH}?v=0.1.0"})
    await resources.async_create_item({"res_type": "module", "url": "/local/other-card.js"})
    await resources.async_create_item({"res_type": "module", "url": CARD_URL})
    await resources.async_create_item({"res_type": "js", "url": CARD_PATH})
    await _setup(hass)
    assert _items(resources) == [
        {"type": "module", "url": CARD_URL},
        {"type": "module", "url": "/local/other-card.js"},
    ]
