"""Bill Pulse: electricity and gas supplies from Italian energy providers."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import CONF_PROVIDER, DOMAIN, PLATFORMS
from .coordinator import BillPulseCoordinator
from .frontend import (
    async_register_card_path,
    async_remove_card_resource,
    async_setup_card_resource,
)
from .providers import PROVIDERS

type BillPulseConfigEntry = ConfigEntry[BillPulseCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the bundled dashboard card."""
    await async_register_card_path(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BillPulseConfigEntry) -> bool:
    """Set up one provider account."""
    # Before the first refresh: the card must exist even if the provider is down.
    await async_setup_card_resource(hass)
    provider_cls = PROVIDERS[entry.data[CONF_PROVIDER]]
    credentials = {k: v for k, v in entry.data.items() if k != CONF_PROVIDER}
    provider = provider_cls(async_get_clientsession(hass), credentials)
    coordinator = BillPulseCoordinator(hass, entry, provider)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: BillPulseConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BillPulseConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: BillPulseConfigEntry) -> None:
    """Remove the card resource with the last account."""
    if not hass.config_entries.async_entries(DOMAIN):
        await async_remove_card_resource(hass)
