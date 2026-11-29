"""Serve the bundled Lovelace card and register it as a dashboard resource."""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlsplit

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import CARD_FILENAME, CARD_URL_PATH, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_register_card_path(hass: HomeAssistant) -> None:
    """Serve www/<card> at CARD_URL_PATH (cached: the URL carries the version)."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL_PATH, str(Path(__file__).parent / "www" / CARD_FILENAME), True)]
    )


async def async_setup_card_resource(hass: HomeAssistant) -> None:
    """Add or update the card resource (idempotent: safe from every entry).

    Storage-mode resources get exactly one entry for the card, whose ?v= follows the
    integration version. Resources managed in YAML cannot be written, so the card is
    loaded as an extra frontend module instead.
    """
    data = hass.data.get(LOVELACE_DATA)
    if data is None:
        _LOGGER.debug("Lovelace is not loaded: card resource not registered")
        return
    url = f"{CARD_URL_PATH}?v={(await async_get_integration(hass, DOMAIN)).version}"
    # The card is optional: a resource store failure must not stop the data from loading.
    try:
        await _async_write_resource(hass, data.resources, url)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning(
            "Could not register the dashboard resource %s (%s): add it manually to use the card",
            url,
            type(err).__name__,
        )


async def _async_write_resource(hass: HomeAssistant, resources, url: str) -> None:
    await resources.async_get_info()  # loads the stored resources

    if not isinstance(resources, ResourceStorageCollection):
        _LOGGER.info("Dashboard resources are managed in YAML: loading %s as a frontend module", url)
        add_extra_js_url(hass, url)
        return

    ours = [item for item in resources.async_items() if _path(item["url"]) == CARD_URL_PATH]
    if not ours:
        await resources.async_create_item({"res_type": "module", "url": url})
        return
    if ours[0]["url"] != url:
        await resources.async_update_item(ours[0]["id"], {"res_type": "module", "url": url})
    for extra in ours[1:]:  # never keep duplicates
        await resources.async_delete_item(extra["id"])


async def async_remove_card_resource(hass: HomeAssistant) -> None:
    """Remove the card resource (the integration has no entry left)."""
    data = hass.data.get(LOVELACE_DATA)
    if data is None or not isinstance(data.resources, ResourceStorageCollection):
        return
    await data.resources.async_get_info()
    for item in list(data.resources.async_items()):
        if _path(item["url"]) == CARD_URL_PATH:
            await data.resources.async_delete_item(item["id"])


def _path(url: str) -> str:
    return urlsplit(url).path
