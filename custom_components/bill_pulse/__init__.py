"""Bill Pulse: electricity and gas supplies from Italian energy providers."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import CONF_PROVIDER, DOMAIN, PLATFORMS
from .coordinator import BillPulseCoordinator
from .frontend import (
    async_register_card_path,
    async_remove_card_resource,
    async_setup_card_resource,
)
from .providers import PROVIDERS
from .services import async_setup_services
from .statistics import StatisticsImporter, async_remove_store

type BillPulseConfigEntry = ConfigEntry[BillPulseCoordinator]

_CACHE_VERSION = 1


def _cache_store(hass: HomeAssistant, entry_id: str) -> Store[dict]:
    """What a provider keeps across restarts (e.g. Plenitude closed months)."""
    return Store(hass, _CACHE_VERSION, f"{DOMAIN}.cache.{entry_id}")

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the bundled dashboard card and register the services."""
    await async_register_card_path(hass)
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BillPulseConfigEntry) -> bool:
    """Set up one provider account."""
    # Before the first refresh: the card must exist even if the provider is down.
    await async_setup_card_resource(hass)
    provider_cls = PROVIDERS[entry.data[CONF_PROVIDER]]
    credentials = {k: v for k, v in entry.data.items() if k != CONF_PROVIDER}
    # A session of its own is detached by Home Assistant when the entry unloads.
    session = async_create_clientsession(hass) if provider_cls.OWN_SESSION else async_get_clientsession(hass)
    provider = provider_cls(session, credentials)

    # What this load knows about the entry. Data pushed by the provider is
    # recorded so the update listener can tell it from an outside change (reauth).
    options_at_setup = dict(entry.options)
    known_data = dict(entry.data)

    @callback
    def _store_credentials(new_credentials: dict[str, str]) -> None:
        nonlocal known_data
        known_data = {CONF_PROVIDER: entry.data[CONF_PROVIDER], **new_credentials}
        hass.config_entries.async_update_entry(entry, data=known_data)

    provider.on_credentials_update = _store_credentials

    async def _async_entry_updated(hass: HomeAssistant, updated: BillPulseConfigEntry) -> None:
        # Reload on an options change or a data change we did not make ourselves.
        if dict(updated.options) != options_at_setup or dict(updated.data) != known_data:
            await hass.config_entries.async_reload(updated.entry_id)

    cache = _cache_store(hass, entry.entry_id)
    if isinstance(saved := await cache.async_load(), dict):
        provider.restore_cache(saved)
    cached = saved

    coordinator = BillPulseCoordinator(hass, entry, provider)

    @callback
    def _save_cache() -> None:
        nonlocal cached
        state = provider.cache_state()
        if state is not None and state != cached:
            cached = state
            hass.async_create_task(cache.async_save(state))

    entry.async_on_unload(coordinator.async_add_listener(_save_cache))
    await coordinator.async_config_entry_first_refresh()
    _save_cache()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))

    # Energy statistics after each successful update, in the background: their
    # errors never fail the update nor start a reauth.
    importer = StatisticsImporter(hass, entry)
    coordinator.statistics = importer

    @callback
    def _import_statistics() -> None:
        if coordinator.last_update_success:
            importer.async_schedule(coordinator)

    entry.async_on_unload(coordinator.async_add_listener(_import_statistics))
    _import_statistics()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BillPulseConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: BillPulseConfigEntry) -> None:
    """Forget the entry's statistics prices; remove the card resource with the last account."""
    await async_remove_store(hass, entry.entry_id)
    await _cache_store(hass, entry.entry_id).async_remove()
    if not hass.config_entries.async_entries(DOMAIN):
        await async_remove_card_resource(hass)
